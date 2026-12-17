"""The orchestrator: moves tasks through a factory's blueprint (docs/stages.md).

Deterministic code, no model (D4). Each step reads the task's projection and
appends the events for one decision:

- a new task is routed (``task.routed`` + ``stage.entered``), or enters
  ``blueprint.start`` when there is no router;
- a task in a stage with no run in progress either hits a limit
  (``limit.exceeded`` + ``task.state_changed`` to ``needs_human``) or gets a
  run, whose output is checked and recorded; a successful run's
  ``run.finished`` is appended together with its transition, so the log
  never holds a finished run without its consequence;
- a failed run leaves the task in its stage, so the next step tries again
  until the stage's ``maxRuns`` is reached.

The store checks consistency; this module decides what comes next.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from pydantic import ValidationError

from aspire_cf.config import Factory
from aspire_cf.config.schema import ROUTER, SYSTEM_STATES, Stage
from aspire_cf.orchestrator.backend import AgentBackend, RunOutput, RunRequest
from aspire_cf.orchestrator.result import ResultError, StageResult, check_result
from aspire_cf.orchestrator.router import route
from aspire_cf.store import (
    TERMINAL_STATES,
    ArtifactCreated,
    CostRecorded,
    DeliverableCreated,
    LimitExceeded,
    Payload,
    RunFinished,
    RunStarted,
    StageEntered,
    Store,
    StoreError,
    TaskRouted,
    TaskStateChanged,
    TaskView,
    new_run_id,
)
from aspire_cf.store.events import ArtifactKind, RunStatus, TaskState

log = logging.getLogger(__name__)

#: A safety net only: limits end every task long before this.
MAX_STEPS = 10_000
RESULT_ERROR = "result-error.txt"


class OrchestratorError(RuntimeError):
    """The orchestrator cannot work on a task or factory."""


def unsupported(factory: Factory) -> list[str]:
    """Configuration the orchestrator does not execute yet (empty when all is supported)."""
    problems: list[str] = []
    for name, stage in factory.config.blueprint.stages.items():
        if stage.gate is not None:
            problems.append(f"stage {name!r}: human gates come in Phase 2")
        if "pull-request" in (stage.deliverable or []):
            problems.append(f"stage {name!r}: pull-request deliverables need the GitHub step")
    return problems


class Orchestrator:
    """Runs tasks of one factory with one agent backend."""

    def __init__(
        self,
        store: Store,
        factory: Factory,
        backend: AgentBackend,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        problems = unsupported(factory)
        if problems:
            raise OrchestratorError("; ".join(problems))
        self._store = store
        self._factory = factory
        self._config = factory.config
        self._backend = backend
        #: Wall time is measured against task.created, so use the store's clock by default.
        self._clock = clock or store.now

    # --------------------------------------------------------------- steps

    def drive(self, task_id: str) -> TaskView:
        """Advance the task until it is no longer active; returns its final view."""
        for _ in range(MAX_STEPS):
            if not self.advance(task_id):
                return self._task(task_id)
        raise OrchestratorError(f"task {task_id} took more than {MAX_STEPS} steps")

    def advance(self, task_id: str) -> bool:
        """Take one step; False when the task is not active (nothing to do)."""
        task = self._task(task_id)
        if task.state != "active":
            return False
        running = [r.id for r in self._store.runs(task_id) if r.status == "running"]
        if running:
            raise OrchestratorError(
                f"task {task_id}: run {running[0]} is in progress; "
                "if the process running it is gone, recover the task first"
            )
        if task.stage is None:
            self._enter_first_stage(task)
            return True
        stage = self._config.blueprint.stages.get(task.stage)
        if stage is None:
            raise OrchestratorError(
                f"task {task_id} is in stage {task.stage!r}, which factory "
                f"{self._config.id!r} does not have"
            )
        exceeded = self._limit_exceeded(task, task.stage, stage)
        if exceeded is not None:
            self._store.append_all(
                task_id,
                "orchestrator",
                [exceeded, TaskStateChanged(state="needs_human", reason=exceeded.limit)],
            )
            log.info("%s: %s exceeded in %s", task_id, exceeded.limit, task.stage)
            return True
        self._run(task, task.stage, stage)
        return True

    def _task(self, task_id: str) -> TaskView:
        task = self._store.task(task_id)
        if task is None:
            raise OrchestratorError(f"task {task_id} does not exist")
        if task.factory != self._config.id:
            raise OrchestratorError(
                f"task {task_id} belongs to factory {task.factory!r}, not {self._config.id!r}"
            )
        return task

    def _enter_first_stage(self, task: TaskView) -> None:
        router = self._config.router
        if self._config.blueprint.start == ROUTER and router is not None:
            target, rule = route(router, task.source, task.labels)
            self._store.append_all(
                task.id, "router", [TaskRouted(to=target, rule=rule), StageEntered(stage=target)]
            )
            log.info("%s: routed to %s (rule %s)", task.id, target, rule)
        else:
            self._store.append(
                task.id, "orchestrator", StageEntered(stage=self._config.blueprint.start)
            )

    # -------------------------------------------------------------- limits

    def _elapsed(self, task: TaskView) -> timedelta:
        return self._clock() - task.created_at

    def _limit_exceeded(self, task: TaskView, name: str, stage: Stage) -> LimitExceeded | None:
        """The first limit the next run would break: cost, then wall time, then runs."""
        budget = self._config.defaults.budget
        if task.cost_usd >= budget.max_cost_usd:
            return LimitExceeded(
                limit="max_cost_usd",
                stage=name,
                maximum=budget.max_cost_usd,
                observed=round(task.cost_usd, 6),
            )
        minutes = self._elapsed(task).total_seconds() / 60
        if minutes >= budget.max_wall_minutes:
            return LimitExceeded(
                limit="max_wall_minutes",
                stage=name,
                maximum=budget.max_wall_minutes,
                observed=round(minutes, 3),
            )
        maximum = stage.max_runs or self._config.defaults.limits.max_runs_per_stage
        runs = self._store.runs_in_stage(task.id, name)
        if runs >= maximum:
            # observed: the number the refused run would have had
            return LimitExceeded(limit="max_runs", stage=name, maximum=maximum, observed=runs + 1)
        return None

    # ---------------------------------------------------------------- runs

    def _run(self, task: TaskView, name: str, stage: Stage) -> None:
        run = new_run_id()
        attempt = self._store.runs_in_stage(task.id, name) + 1
        self._store.append(
            task.id,
            "orchestrator",
            RunStarted(run=run, stage=name, worker=stage.worker, model=stage.model),
        )
        remaining = timedelta(minutes=self._config.defaults.budget.max_wall_minutes)
        request = RunRequest(
            task=task.id,
            run=run,
            stage=name,
            attempt=attempt,
            spec=stage,
            worker=self._factory.workers[stage.worker],
            model=self._config.models.profiles[stage.model],
            prompt=self._factory.prompts[name],
            snapshot=task.snapshot,
            inputs=tuple(self._store.task_artifacts(task.id)),
            timeout=max(remaining - self._elapsed(task), timedelta(0)),
        )
        log.info("%s: %s run %d started (%s)", task.id, name, attempt, run)
        try:
            output = self._backend.run(request)
        except Exception as exc:  # a broken backend must not leave the run open
            log.exception("%s: backend %s failed", task.id, self._backend.name)
            output = RunOutput(status="failed", log=f"{type(exc).__name__}: {exc}\n".encode())
        self._finish(task, name, stage, run, output)

    def _artifact(
        self,
        events: list[Payload],
        data: bytes,
        *,
        kind: ArtifactKind,
        name: str,
        media_type: str,
        run: str,
    ) -> str:
        digest = self._store.artifacts.put(data)
        events.append(
            ArtifactCreated(
                digest=digest, kind=kind, name=name, media_type=media_type, size=len(data), run=run
            )
        )
        return digest

    def _record_output(
        self, task: str, name: str, stage: Stage, run: str, output: RunOutput
    ) -> tuple[StageResult | None, str | None, list[str], str | None]:
        """Store what the run produced (actor ``runner``).

        Returns the checked result (None if the run failed), the digest of
        ``result.json``, the digests of report artifacts and the problem found.
        """
        events: list[Payload] = []
        result_digest = None
        if output.result_json is not None:
            result_digest = self._artifact(
                events,
                output.result_json,
                kind="result",
                name="result.json",
                media_type="application/json",
                run=run,
            )
        if output.log is not None:
            self._artifact(
                events, output.log, kind="log", name="run.log", media_type="text/plain", run=run
            )
        result: StageResult | None = None
        problem: str | None = None
        if output.status == "completed":
            try:
                if output.result_json is None:
                    raise ResultError("the run wrote no result.json")
                result = check_result(output.result_json, output.files, name, stage)
            except ResultError as exc:
                problem = str(exc)
        reports: list[str] = []
        for item in result.artifacts if result is not None else []:
            digest = self._artifact(
                events,
                output.files[item.path],
                kind=item.kind,
                name=item.path,
                media_type=item.media_type,
                run=run,
            )
            if item.kind == "report":
                reports.append(digest)
        try:
            events += [
                CostRecorded(
                    run=run,
                    model=cost.model,
                    usd=cost.usd,
                    input_tokens=cost.input_tokens,
                    output_tokens=cost.output_tokens,
                )
                for cost in output.costs
            ]
            if events:
                self._store.append_all(task, "runner", events)
        except (StoreError, ValidationError) as exc:
            return None, None, [], f"the run's output could not be recorded: {exc}"
        return result, result_digest, reports, problem

    def _finish(self, task: TaskView, name: str, stage: Stage, run: str, output: RunOutput) -> None:
        result, result_digest, reports, problem = self._record_output(
            task.id, name, stage, run, output
        )
        events: list[Payload] = []
        if problem is not None:
            self._artifact(
                events,
                (problem + "\n").encode(),
                kind="log",
                name=RESULT_ERROR,
                media_type="text/plain",
                run=run,
            )
        if result is None:
            status: RunStatus = "timed_out" if output.status == "timed_out" else "failed"
            events.append(RunFinished(run=run, status=status, outcome=None, result=result_digest))
            self._store.append_all(task.id, "orchestrator", events)
            log.info("%s: %s run %s %s", task.id, name, run, status)
            return
        events.append(
            RunFinished(run=run, status="succeeded", outcome=result.outcome, result=result_digest)
        )
        if "report" in (stage.deliverable or []):
            events += [DeliverableCreated(kind="report", artifact=d) for d in reports]
        target = stage.transitions[result.outcome]
        if target in SYSTEM_STATES:
            state: TaskState = "done" if target == "done" else "needs_human"
            events.append(TaskStateChanged(state=state, reason=result.outcome))
        else:
            events.append(StageEntered(stage=target))
        self._store.append_all(task.id, "orchestrator", events)
        log.info("%s: %s → %s → %s", task.id, name, result.outcome, target)


# ------------------------------------------------- outside the step loop


def recover(store: Store, task_id: str) -> list[str]:
    """Mark runs left running by a stopped orchestrator as failed; returns their ids.

    Use only when no process is running the task any more. Recovered runs
    count towards ``maxRuns``.
    """
    running = [r.id for r in store.runs(task_id) if r.status == "running"]
    for run in running:
        note = b"run lost: the orchestrator running it stopped\n"
        digest = store.artifacts.put(note)
        store.append_all(
            task_id,
            "orchestrator",
            [
                ArtifactCreated(
                    digest=digest,
                    kind="log",
                    name=RESULT_ERROR,
                    media_type="text/plain",
                    size=len(note),
                    run=run,
                ),
                RunFinished(run=run, status="failed", outcome=None),
            ],
        )
    return running


def cancel(store: Store, task_id: str, actor: str) -> None:
    """Cancel a task that is not finished, finishing a run in progress as cancelled."""
    task = store.task(task_id)
    if task is None:
        raise OrchestratorError(f"task {task_id} does not exist")
    if task.state in TERMINAL_STATES:
        raise OrchestratorError(f"task {task_id} is already {task.state}")
    events: list[Payload] = [
        RunFinished(run=r.id, status="cancelled", outcome=None)
        for r in store.runs(task_id)
        if r.status == "running"
    ]
    events.append(TaskStateChanged(state="cancelled", reason="cancelled"))
    store.append_all(task_id, actor, events)
