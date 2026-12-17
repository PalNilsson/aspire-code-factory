"""A fake agent backend: no model, no sandbox, deterministic output.

For each run it picks a step from a script, by stage and attempt, or else
the stage's first declared outcome. A step is an outcome name or one of
``FAIL`` (the run fails), ``TIMEOUT`` (it times out) and ``INVALID`` (it
reports an outcome the stage did not declare). The output depends only on
the stage, the attempt and the snapshot, so a replay produces identical
artifacts.
"""

import json
from collections.abc import Iterable, Mapping, Sequence

from aspire_cf.config import Factory
from aspire_cf.orchestrator.backend import CostRecord, RunOutput, RunRequest

FAIL = "FAIL"
TIMEOUT = "TIMEOUT"
INVALID = "INVALID"
SPECIAL = (FAIL, TIMEOUT, INVALID)
UNDECLARED = "undeclared"


class FakeBackend:
    name = "fake"

    def __init__(
        self, script: Mapping[str, Sequence[str]] | None = None, *, cost_usd: float = 0.0
    ) -> None:
        self._script = dict(script or {})
        self._cost_usd = cost_usd

    def step(self, request: RunRequest) -> str:
        steps = self._script.get(request.stage, ())
        if request.attempt <= len(steps):
            return steps[request.attempt - 1]
        return next(iter(request.spec.outcomes))

    def run(self, request: RunRequest) -> RunOutput:
        step = self.step(request)
        costs = (
            (CostRecord(model=request.spec.model, usd=self._cost_usd),) if self._cost_usd else ()
        )
        if step == FAIL:
            return RunOutput(status="failed", costs=costs, log=b"fake backend: run failed\n")
        if step == TIMEOUT:
            return RunOutput(status="timed_out", costs=costs, log=b"fake backend: timed out\n")
        result, files = fake_output(
            stage=request.stage,
            attempt=request.attempt,
            step=step,
            deliverable=request.spec.deliverable or [],
            snapshot=request.snapshot,
        )
        return RunOutput(status="completed", result_json=result, files=files, costs=costs)


def fake_output(
    *,
    stage: str,
    attempt: int,
    step: str,
    deliverable: Sequence[str],
    snapshot: str,
    notes: Sequence[str] = (),
) -> tuple[bytes, dict[str, bytes]]:
    """``result.json`` and artifact files for a completed fake run.

    ``step`` is an outcome or ``INVALID``. A report is written when the stage
    delivers one; ``notes`` are extra lines for it. Also used by the fake
    agent inside a sandbox (``acf sandbox fake``).
    """
    outcome = UNDECLARED if step == INVALID else step
    files: dict[str, bytes] = {}
    listed: list[dict[str, str]] = []
    if "report" in deliverable:
        lines = [
            "# Report",
            "",
            "Written by the fake agent backend; no model was called.",
            "",
            f"- Stage: {stage}",
            f"- Attempt: {attempt}",
            f"- Snapshot: {snapshot}",
            *(f"- {note}" for note in notes),
        ]
        files["report.md"] = ("\n".join(lines) + "\n").encode()
        listed.append({"path": "report.md", "kind": "report", "mediaType": "text/markdown"})
    result = {
        "outcome": outcome,
        "summary": f"Fake {stage} run {attempt}: {outcome}.",
        "artifacts": listed,
        "metrics": {"attempt": attempt},
    }
    return (json.dumps(result, indent=2, sort_keys=True) + "\n").encode(), files


def parse_script(items: Iterable[str]) -> dict[str, list[str]]:
    """Parse ``STAGE=STEP[,STEP...]`` items (one per stage)."""
    script: dict[str, list[str]] = {}
    for item in items:
        stage, sep, steps = item.partition("=")
        stage = stage.strip()
        if not sep or not stage or not steps.strip():
            raise ValueError(f"{item!r}: expected STAGE=STEP[,STEP...]")
        if stage in script:
            raise ValueError(f"stage {stage!r} is scripted twice")
        script[stage] = [s.strip() for s in steps.split(",")]
    return script


def check_script(script: Mapping[str, Sequence[str]], factory: Factory) -> list[str]:
    """Problems with a script for ``factory``: unknown stages and outcomes."""
    stages = factory.config.blueprint.stages
    problems: list[str] = []
    for stage, steps in script.items():
        if stage not in stages:
            problems.append(f"{stage!r} is not a stage of factory {factory.config.id!r}")
            continue
        allowed = [*stages[stage].outcomes, *SPECIAL]
        problems += [
            f"{stage}: {step!r} is not one of {', '.join(allowed)}"
            for step in steps
            if step not in allowed
        ]
    return problems
