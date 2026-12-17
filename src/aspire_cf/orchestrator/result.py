"""``result.json``: what every agent stage run must write (docs/interfaces.md).

::

    {
      "outcome": "ready",
      "summary": "One paragraph for the report.",
      "artifacts": [{"path": "report.md", "kind": "report", "mediaType": "text/markdown"}],
      "metrics": {"tests_passed": 12}
    }

The file comes from a sandbox, so it is untrusted: it is stored as an
artifact as it is, and only the checked outcome reaches the event log.
"""

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from pydantic.alias_generators import to_camel

from aspire_cf.config.schema import Outcome, Stage
from aspire_cf.store.events import FileName, MediaType

#: Kinds a worker may give its files; ``snapshot`` and ``result`` are the factory's.
WorkerArtifactKind = Literal["transcript", "spec", "diff", "log", "report", "note", "other"]
MetricName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]

MAX_ARTIFACTS = 100
MAX_SUMMARY = 10_000


class ResultError(ValueError):
    """A run's output breaks the result contract or the stage's declarations."""


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
    )


class ResultArtifact(_Model):
    path: FileName = Field(description="File name in /outputs/artifacts/")
    kind: WorkerArtifactKind
    media_type: MediaType


class StageResult(_Model):
    outcome: Outcome
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY)
    artifacts: list[ResultArtifact] = Field(
        default_factory=list[ResultArtifact], max_length=MAX_ARTIFACTS
    )
    metrics: dict[MetricName, float] = Field(default_factory=dict[str, float], max_length=64)


def check_result(
    data: bytes, files: Mapping[str, bytes], stage_name: str, stage: Stage
) -> StageResult:
    """Parse ``result.json`` and check it against the stage and the files.

    The outcome must be declared, the listed files and the files present must
    be the same, and a stage with ``deliverable: [report]`` must list a report
    when its outcome leads to ``done``.
    """
    try:
        result = StageResult.model_validate_json(data)
    except ValidationError as exc:
        raise ResultError(f"result.json is invalid: {exc}") from None
    if result.outcome not in stage.outcomes:
        declared = ", ".join(sorted(stage.outcomes))
        raise ResultError(
            f"stage {stage_name!r} did not declare outcome {result.outcome!r} "
            f"(declared: {declared})"
        )
    listed = [a.path for a in result.artifacts]
    if len(set(listed)) != len(listed):
        raise ResultError("result.json lists a file twice")
    if set(listed) != set(files):
        missing = sorted(set(listed) - set(files))
        unlisted = sorted(set(files) - set(listed))
        raise ResultError(
            f"listed files and files present differ: missing {missing}, not listed {unlisted}"
        )
    to_done = stage.transitions[result.outcome] == "done"
    wants_report = "report" in (stage.deliverable or [])
    if to_done and wants_report and not any(a.kind == "report" for a in result.artifacts):
        raise ResultError(f"stage {stage_name!r} must deliver a report before 'done'")
    return result
