"""The agent backend interface: run one stage of one task (docs/interfaces.md).

A backend gets a :class:`RunRequest` and returns a :class:`RunOutput`: the
raw ``result.json`` and the files from ``/outputs/artifacts/``, exactly as
the sandbox left them. The orchestrator validates both; a backend does not
decide whether an outcome is acceptable. Costs come from the model gateway
in real backends, never from the sandbox.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal, Protocol

from aspire_cf.config import Worker
from aspire_cf.config.schema import ModelProfile, Stage
from aspire_cf.store import ArtifactView


@dataclass(frozen=True)
class RunRequest:
    task: str
    run: str
    stage: str
    #: 1 for the stage's first run in this task, 2 for the next, ...
    attempt: int
    spec: Stage
    worker: Worker
    model: ModelProfile
    prompt: str
    #: Digest of the intake record.
    snapshot: str
    #: The task's artifacts so far, oldest first.
    inputs: tuple[ArtifactView, ...]
    #: What is left of the task's wall-time budget; the backend stops the run after it.
    timeout: timedelta


@dataclass(frozen=True)
class CostRecord:
    model: str  # model profile
    usd: float
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class RunOutput:
    #: ``completed``: the sandbox exited normally; ``result_json`` decides the rest.
    status: Literal["completed", "failed", "timed_out"]
    result_json: bytes | None = None
    #: ``/outputs/artifacts/``: file name → content.
    files: Mapping[str, bytes] = field(default_factory=dict[str, bytes])
    costs: Sequence[CostRecord] = ()
    #: The sandbox's own log, kept as an artifact.
    log: bytes | None = None


class AgentBackend(Protocol):
    name: str

    def run(self, request: RunRequest) -> RunOutput: ...
