"""The sandbox contract, seen from both sides (docs/interfaces.md).

::

    /inputs/task.json       what to do: stage, outcomes, model, files below (read-only)
    /inputs/prompt.md       the stage prompt
    /inputs/role.md         the worker's role prompt
    /inputs/request.md      the request text (untrusted)
    /inputs/artifacts/      the task's earlier artifacts, NNN-<name>
                            (all of /inputs is redacted: secrets and, for external
                            models, identifiers are <LABEL_n> placeholders)
    /workspace/<repo-id>/   each repository at the task's pinned commit
    /outputs/result.json    required: outcome, summary, artifacts, metrics
    /outputs/artifacts/     files listed in result.json

The paths can be moved with ``ACF_SANDBOX_INPUTS``, ``ACF_SANDBOX_OUTPUTS``
and ``ACF_SANDBOX_WORKSPACE`` (the process runner does this). This module
also holds ``acf sandbox fake``, the fake agent that runs inside a sandbox
until a real coding-agent harness does.
"""

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from aspire_cf.orchestrator.fake import FAIL, TIMEOUT, fake_output

SANDBOX_FORMAT: Literal["acf.sandbox/v0"] = "acf.sandbox/v0"
INPUTS = Path("/inputs")
OUTPUTS = Path("/outputs")
WORKSPACE = Path("/workspace")
ENV_INPUTS = "ACF_SANDBOX_INPUTS"
ENV_OUTPUTS = "ACF_SANDBOX_OUTPUTS"
ENV_WORKSPACE = "ACF_SANDBOX_WORKSPACE"
#: For the fake agent: the step to take (an outcome, FAIL, TIMEOUT or INVALID).
ENV_FAKE_STEP = "ACF_FAKE_STEP"
TASK_FILE = "task.json"
RESULT_FILE = "result.json"
ARTIFACTS_DIR = "artifacts"


class _Model(BaseModel):
    # Unknown fields are ignored: an older agent image must still read the
    # task.json of a newer factory. Additive changes keep acf.sandbox/v0.
    model_config = ConfigDict(
        extra="ignore",
        frozen=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
    )


class InputArtifact(_Model):
    file: str = Field(description="Path under /inputs")
    digest: str
    kind: str
    name: str
    media_type: str
    run: str | None = None
    stage: str | None = None


class InputRepository(_Model):
    id: str
    url: str
    sha: str
    path: str = Field(description="Directory under /workspace")


class ModelInfo(_Model):
    profile: str
    provider: str
    model: str
    family: str
    data_policy: str


class SandboxTask(_Model):
    """``/inputs/task.json``."""

    format: Literal["acf.sandbox/v0"] = SANDBOX_FORMAT
    task: str
    run: str
    stage: str
    attempt: int
    outcomes: dict[str, str]
    deliverable: list[str]
    worker: str
    backend: str
    model: ModelInfo
    timeout_seconds: int
    snapshot: str
    prompt: str = "prompt.md"
    role: str = "role.md"
    request: str = "request.md"
    artifacts: list[InputArtifact] = Field(default_factory=list[InputArtifact])
    #: Artifacts not passed on because they could not be scanned for secrets.
    withheld: list[str] = Field(default_factory=list[str])
    repositories: list[InputRepository] = Field(default_factory=list[InputRepository])


def paths(environ: Mapping[str, str]) -> tuple[Path, Path, Path]:
    """Inputs, outputs and workspace directories."""
    return (
        Path(environ.get(ENV_INPUTS) or INPUTS),
        Path(environ.get(ENV_OUTPUTS) or OUTPUTS),
        Path(environ.get(ENV_WORKSPACE) or WORKSPACE),
    )


def _head(repo: Path) -> str:
    """The checked-out commit, read without git (images need not have it)."""
    try:
        return (repo / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return "missing"


def fake_agent(environ: Mapping[str, str] | None = None) -> int:
    """``acf sandbox fake``: act like an agent, without a model."""
    env = os.environ if environ is None else environ
    inputs, outputs, workspace = paths(env)
    task = SandboxTask.model_validate_json((inputs / TASK_FILE).read_bytes())
    step = env.get(ENV_FAKE_STEP) or next(iter(task.outcomes))
    print(f"fake agent: {task.stage} attempt {task.attempt}, step {step}", flush=True)
    if step == FAIL:
        print("fake agent: failing as scripted", file=sys.stderr)
        return 1
    if step == TIMEOUT:
        while True:  # until the runner stops the sandbox
            time.sleep(60)
    request = (inputs / task.request).read_text(encoding="utf-8")
    notes = [f"Request: {len(request)} characters", f"Inputs: {len(task.artifacts)} artifacts"]
    notes += [f"Workspace {r.id}: {_head(workspace / r.path)}" for r in task.repositories]
    result, files = fake_output(
        stage=task.stage,
        attempt=task.attempt,
        step=step,
        deliverable=task.deliverable,
        snapshot=task.snapshot,
        notes=notes,
    )
    artifacts = outputs / ARTIFACTS_DIR
    artifacts.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (artifacts / name).write_bytes(data)
    (outputs / RESULT_FILE).write_bytes(result)  # last: its presence means "done"
    return 0
