"""Apply events to the projection tables.

The projector also checks that each event fits the log so far (the task
exists and is not finished, a run is not finished twice, a gate is decided
once, ...). A failed check raises :class:`ProjectionError`, and the append
that carried the event is rolled back, so the log never holds an event the
projections cannot explain. It checks consistency only; which stage comes
next is the orchestrator's business.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aspire_cf.store.events import (
    TERMINAL_STATES,
    ArtifactCreated,
    CostRecorded,
    DeliverableCreated,
    Event,
    GateDecided,
    GateOpened,
    LimitExceeded,
    RedactionApplied,
    RunFinished,
    RunStarted,
    StageEntered,
    TaskCreated,
    TaskRouted,
    TaskStateChanged,
)
from aspire_cf.store.tables import DeliverableRow, GateRow, RunRow, TaskArtifactRow, TaskRow


class ProjectionError(ValueError):
    """An event does not fit the log so far."""


def apply(session: Session, event: Event) -> None:
    payload = event.payload
    if isinstance(payload, TaskCreated):
        _task_created(session, event, payload)
        return
    task = session.get(TaskRow, event.task)
    if task is None:
        raise ProjectionError(f"{event.type}: task {event.task} does not exist")
    if task.state in TERMINAL_STATES:
        raise ProjectionError(f"{event.type}: task {event.task} is {task.state}")
    handler = _HANDLERS.get(type(payload))
    if handler is None:  # pragma: no cover - every payload type has a handler (tested)
        raise ProjectionError(f"no projection for {event.type}")
    handler(session, task, event, payload)
    task.updated_at = event.at
    task.last_seq = event.seq


def _task_created(session: Session, event: Event, p: TaskCreated) -> None:
    if session.get(TaskRow, event.task) is not None:
        raise ProjectionError(f"task.created: task {event.task} already exists")
    if p.replay_of is not None and session.get(TaskRow, p.replay_of) is None:
        raise ProjectionError(f"task.created: replayed task {p.replay_of} does not exist")
    session.add(
        TaskRow(
            id=event.task,
            factory=p.factory,
            source=p.source,
            labels=list(p.labels),
            snapshot=p.snapshot,
            state="active",
            stage=None,
            cost_usd=0.0,
            created_at=event.at,
            updated_at=event.at,
            last_seq=event.seq,
        )
    )
    session.flush()


def _running_run(session: Session, task: TaskRow) -> RunRow | None:
    return session.scalars(
        select(RunRow).where(RunRow.task == task.id, RunRow.status == "running")
    ).first()


def _open_gate(session: Session, task: TaskRow) -> GateRow | None:
    return session.scalars(
        select(GateRow).where(GateRow.task == task.id, GateRow.status == "open")
    ).first()


def _run_of(session: Session, task: TaskRow, run_id: str, event: Event) -> RunRow:
    run = session.get(RunRow, run_id)
    if run is None or run.task != task.id:
        raise ProjectionError(f"{event.type}: run {run_id} is not a run of task {task.id}")
    return run


def _routed(session: Session, task: TaskRow, event: Event, p: TaskRouted) -> None:
    if task.stage is not None:
        raise ProjectionError(f"task.routed: task {task.id} is already in stage {task.stage}")


def _stage_entered(session: Session, task: TaskRow, event: Event, p: StageEntered) -> None:
    if _running_run(session, task) is not None:
        raise ProjectionError(f"stage.entered: task {task.id} has a run in progress")
    if _open_gate(session, task) is not None:
        raise ProjectionError(f"stage.entered: task {task.id} has an open gate")
    task.stage = p.stage


def _run_started(session: Session, task: TaskRow, event: Event, p: RunStarted) -> None:
    if session.get(RunRow, p.run) is not None:
        raise ProjectionError(f"run.started: run {p.run} already exists")
    if p.stage != task.stage:
        raise ProjectionError(
            f"run.started: task {task.id} is in stage {task.stage}, not {p.stage}"
        )
    if _running_run(session, task) is not None:
        raise ProjectionError(f"run.started: task {task.id} already has a run in progress")
    session.add(
        RunRow(
            id=p.run,
            task=task.id,
            stage=p.stage,
            worker=p.worker,
            model=p.model,
            status="running",
            outcome=None,
            result=None,
            cost_usd=0.0,
            started_at=event.at,
            finished_at=None,
        )
    )
    session.flush()


def _run_finished(session: Session, task: TaskRow, event: Event, p: RunFinished) -> None:
    run = _run_of(session, task, p.run, event)
    if run.status != "running":
        raise ProjectionError(f"run.finished: run {p.run} already finished ({run.status})")
    run.status = p.status
    run.outcome = p.outcome
    run.result = p.result
    run.finished_at = event.at


def _gate_opened(session: Session, task: TaskRow, event: Event, p: GateOpened) -> None:
    if session.get(GateRow, p.gate) is not None:
        raise ProjectionError(f"gate.opened: gate {p.gate} already exists")
    if p.stage != task.stage:
        raise ProjectionError(
            f"gate.opened: task {task.id} is in stage {task.stage}, not {p.stage}"
        )
    if _open_gate(session, task) is not None:
        raise ProjectionError(f"gate.opened: task {task.id} already has an open gate")
    session.add(
        GateRow(
            id=p.gate,
            task=task.id,
            stage=p.stage,
            kind=p.kind,
            subject=p.subject,
            status="open",
            decision=None,
            human=None,
            note=None,
            opened_at=event.at,
            decided_at=None,
        )
    )


def _gate_decided(session: Session, task: TaskRow, event: Event, p: GateDecided) -> None:
    gate = session.get(GateRow, p.gate)
    if gate is None or gate.task != task.id:
        raise ProjectionError(f"gate.decided: gate {p.gate} is not a gate of task {task.id}")
    if gate.status != "open":
        raise ProjectionError(f"gate.decided: gate {p.gate} is {gate.status}")
    gate.status = "decided"
    gate.decision = p.decision
    gate.human = p.human
    gate.note = p.note
    gate.decided_at = event.at


def _artifact_created(session: Session, task: TaskRow, event: Event, p: ArtifactCreated) -> None:
    if p.run is not None:
        _run_of(session, task, p.run, event)
    session.add(
        TaskArtifactRow(
            seq=event.seq,
            task=task.id,
            digest=p.digest,
            kind=p.kind,
            name=p.name,
            media_type=p.media_type,
            size=p.size,
            run=p.run,
        )
    )


def _cost_recorded(session: Session, task: TaskRow, event: Event, p: CostRecorded) -> None:
    run = _run_of(session, task, p.run, event)
    run.cost_usd += p.usd
    task.cost_usd += p.usd


def _limit_exceeded(session: Session, task: TaskRow, event: Event, p: LimitExceeded) -> None:
    """Recorded in the log only; the state change that follows is its own event."""


def _redaction_applied(session: Session, task: TaskRow, event: Event, p: RedactionApplied) -> None:
    """Recorded in the log only (audit); the run, if named, must be the task's."""
    if p.run is not None:
        _run_of(session, task, p.run, event)


def _state_changed(session: Session, task: TaskRow, event: Event, p: TaskStateChanged) -> None:
    if p.state == task.state:
        raise ProjectionError(f"task.state_changed: task {task.id} is already {p.state}")
    if p.state in TERMINAL_STATES:
        if _running_run(session, task) is not None:
            raise ProjectionError(
                f"task.state_changed: finish the running run before task {task.id} is {p.state}"
            )
        gate = _open_gate(session, task)
        if gate is not None:
            gate.status = "withdrawn"
            gate.decided_at = event.at
    task.state = p.state


def _deliverable_created(
    session: Session, task: TaskRow, event: Event, p: DeliverableCreated
) -> None:
    session.add(
        DeliverableRow(
            seq=event.seq,
            task=task.id,
            kind=p.kind,
            artifact=p.artifact,
            url=p.url,
            created_at=event.at,
        )
    )


def runs_in_stage(session: Session, task_id: str, stage: str) -> int:
    """How often a stage has run in a task (for ``maxRuns``)."""
    count = session.scalar(
        select(func.count())
        .select_from(RunRow)
        .where(RunRow.task == task_id, RunRow.stage == stage)
    )
    return int(count or 0)


_HANDLERS: dict[type[Any], Callable[[Session, TaskRow, Event, Any], None]] = {
    TaskRouted: _routed,
    StageEntered: _stage_entered,
    RunStarted: _run_started,
    RunFinished: _run_finished,
    GateOpened: _gate_opened,
    GateDecided: _gate_decided,
    ArtifactCreated: _artifact_created,
    CostRecorded: _cost_recorded,
    LimitExceeded: _limit_exceeded,
    TaskStateChanged: _state_changed,
    DeliverableCreated: _deliverable_created,
    RedactionApplied: _redaction_applied,
}
