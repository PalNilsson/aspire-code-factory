"""Event types: the envelope, typed payloads and the identifiers they use.

Untrusted text never goes into an event (docs/data-model.md). Every string in
a payload is an identifier, an enum value, a digest or a URL with a fixed
pattern; anything longer or free-form (trigger text, logs, reasons) is stored
as an artifact and referenced by its digest. A test walks every payload model
to keep it that way.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from aspire_cf.config.schema import FactoryId, Label, Name, Outcome

TaskId = Annotated[str, StringConstraints(pattern=r"^task-[0-9a-f]{16}$")]
RunId = Annotated[str, StringConstraints(pattern=r"^run-[0-9a-f]{16}$")]
GateId = Annotated[str, StringConstraints(pattern=r"^gate-[0-9a-f]{16}$")]
#: SHA-256 of an artifact's content, lower-case hex.
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
#: A human's identity, as the sign-in system names it.
HumanId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$")]
#: Who caused an event: a component, or ``<kind>:<id>`` for humans, triggers
#: and MCP clients. A gate decision also names the human it is made for.
Actor = Annotated[
    str,
    StringConstraints(
        pattern=r"^(system|cli|router|orchestrator|runner|gateway"
        r"|(human|trigger|mcp):[A-Za-z0-9][A-Za-z0-9._@-]{0,127})$"
    ),
]
#: A file name chosen by a worker; no directories, no spaces.
FileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
MediaType = Annotated[
    str, StringConstraints(pattern=r"^[a-z]+/[a-z0-9][a-z0-9.+-]{0,63}$", max_length=96)
]
StateReason = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
HttpsUrl = Annotated[
    str,
    StringConstraints(pattern=r"^https://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+$", max_length=512),
]

TaskState = Literal["active", "needs_human", "done", "cancelled"]
TERMINAL_STATES: frozenset[str] = frozenset({"done", "cancelled"})
RunStatus = Literal["succeeded", "failed", "cancelled", "timed_out"]
ArtifactKind = Literal[
    "snapshot", "result", "transcript", "spec", "diff", "log", "report", "note", "other"
]


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def new_task_id() -> str:
    return _new_id("task")


def new_run_id() -> str:
    return _new_id("run")


def new_gate_id() -> str:
    return _new_id("gate")


class Payload(BaseModel):
    """Base of every payload. ``type`` is the event type name."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    type: ClassVar[str]
    #: Fields holding artifact digests; the store refuses digests it does not hold.
    digest_fields: ClassVar[tuple[str, ...]] = ()

    def digests(self) -> list[str]:
        values = (getattr(self, name) for name in self.digest_fields)
        return [value for value in values if value is not None]


class TaskCreated(Payload):
    type: ClassVar[str] = "task.created"
    digest_fields: ClassVar[tuple[str, ...]] = ("snapshot",)
    factory: FactoryId
    source: Name = Field(description="Trigger kind, e.g. cli, github")
    labels: list[Label] = Field(default_factory=list[str], max_length=32)
    snapshot: Digest = Field(description="Intake record: payload, attachments, versions")
    replay_of: TaskId | None = Field(default=None, description="The task this one replays")


class TaskRouted(Payload):
    type: ClassVar[str] = "task.routed"
    to: Name
    rule: int | None = Field(ge=0, description="Index of the matched rule; null = default")


class StageEntered(Payload):
    type: ClassVar[str] = "stage.entered"
    stage: Name


class RunStarted(Payload):
    type: ClassVar[str] = "run.started"
    run: RunId
    stage: Name
    worker: Name
    model: Name = Field(description="Model profile")


class RunFinished(Payload):
    type: ClassVar[str] = "run.finished"
    digest_fields: ClassVar[tuple[str, ...]] = ("result",)
    run: RunId
    status: RunStatus
    outcome: Outcome | None = Field(description="Declared outcome; only when succeeded")
    result: Digest | None = Field(default=None, description="The run's result.json")

    @model_validator(mode="after")
    def _outcome_when_succeeded(self) -> Self:
        if (self.status == "succeeded") != (self.outcome is not None):
            raise ValueError("an outcome is required exactly when the run succeeded")
        return self


class GateOpened(Payload):
    type: ClassVar[str] = "gate.opened"
    digest_fields: ClassVar[tuple[str, ...]] = ("subject",)
    gate: GateId
    stage: Name
    kind: Literal["human-approval"]
    subject: Digest | None = Field(default=None, description="What is to be decided, e.g. a spec")


class GateDecided(Payload):
    type: ClassVar[str] = "gate.decided"
    digest_fields: ClassVar[tuple[str, ...]] = ("note",)
    gate: GateId
    decision: Outcome
    human: HumanId = Field(description="The human the decision is made for")
    note: Digest | None = Field(default=None, description="The human's reasons, as an artifact")


class ArtifactCreated(Payload):
    type: ClassVar[str] = "artifact.created"
    digest_fields: ClassVar[tuple[str, ...]] = ("digest",)
    digest: Digest
    kind: ArtifactKind
    name: FileName
    media_type: MediaType
    size: int = Field(ge=0)
    run: RunId | None = None


class CostRecorded(Payload):
    type: ClassVar[str] = "cost.recorded"
    run: RunId
    model: Name
    usd: float = Field(ge=0, allow_inf_nan=False)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)


class LimitExceeded(Payload):
    type: ClassVar[str] = "limit.exceeded"
    limit: Literal["max_runs", "max_cost_usd", "max_wall_minutes"]
    stage: Name | None = None
    maximum: float = Field(ge=0, allow_inf_nan=False)
    observed: float = Field(ge=0, allow_inf_nan=False)


RuleName = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", max_length=64)
]


class RedactionApplied(Payload):
    """What the redaction filter replaced: rule names and counts, never content."""

    type: ClassVar[str] = "redaction.applied"
    run: RunId | None = None
    target: Literal["inputs", "model_call"]
    policy: Literal["internal", "external"] = Field(description="The model's dataPolicy")
    counts: dict[RuleName, Annotated[int, Field(ge=1)]] = Field(
        default_factory=dict[str, int], max_length=64, description="Replacements per rule"
    )
    withheld: int = Field(default=0, ge=0, description="Items not passed on: not scannable")


class TaskStateChanged(Payload):
    type: ClassVar[str] = "task.state_changed"
    state: TaskState
    reason: StateReason


class DeliverableCreated(Payload):
    type: ClassVar[str] = "deliverable.created"
    digest_fields: ClassVar[tuple[str, ...]] = ("artifact",)
    kind: Literal["report", "pull-request"]
    artifact: Digest | None = None
    url: HttpsUrl | None = None

    @model_validator(mode="after")
    def _has_content(self) -> Self:
        if self.kind == "report" and self.artifact is None:
            raise ValueError("a report needs its artifact")
        if self.kind == "pull-request" and self.url is None:
            raise ValueError("a pull request needs its URL")
        return self


PAYLOAD_TYPES: dict[str, type[Payload]] = {
    cls.type: cls
    for cls in (
        TaskCreated,
        TaskRouted,
        StageEntered,
        RunStarted,
        RunFinished,
        GateOpened,
        GateDecided,
        ArtifactCreated,
        CostRecorded,
        LimitExceeded,
        TaskStateChanged,
        DeliverableCreated,
        RedactionApplied,
    )
}


@dataclass(frozen=True, slots=True)
class Event:
    """A stored event. ``seq`` orders the whole log; ``id`` is unique."""

    seq: int
    id: str
    task: str
    actor: str
    at: datetime
    payload: Payload

    @property
    def type(self) -> str:
        return self.payload.type
