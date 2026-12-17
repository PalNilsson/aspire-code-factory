import copy
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aspire_cf import intake
from aspire_cf.config import Factory, load_factory
from aspire_cf.config.schema import Router
from aspire_cf.orchestrator import (
    FakeBackend,
    Orchestrator,
    OrchestratorError,
    RunOutput,
    RunRequest,
    cancel,
    check_script,
    parse_script,
    recover,
    route,
    timeline,
    unsupported,
)
from aspire_cf.orchestrator.backend import CostRecord
from aspire_cf.store import (
    PAYLOAD_TYPES,
    Event,
    LimitExceeded,
    RunFinished,
    RunStarted,
    StageEntered,
    Store,
    TaskCreated,
    TaskRouted,
    TaskStateChanged,
    TaskView,
)

ROOT = Path(__file__).resolve().parents[1]
HELLO = ROOT / "examples" / "hello"
WriteFactory = Callable[[dict[str, Any]], Path]


class Clock:
    """Advances only when told to, plus one microsecond per reading (orders events)."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(microseconds=1)
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Iterator[Store]:
    with Store.open(tmp_path / "data", clock=clock) as s:
        yield s


@pytest.fixture
def hello() -> Factory:
    return load_factory(HELLO)


@pytest.fixture
def loop(write_factory: WriteFactory, loop_config: dict[str, Any]) -> Factory:
    return load_factory(write_factory(loop_config))


def run_task(
    store: Store,
    factory: Factory,
    backend: Any = None,
    *,
    labels: list[str] | None = None,
) -> TaskView:
    task = intake.submit(store, factory, "Please fix it.", labels=labels or [])
    return Orchestrator(store, factory, backend or FakeBackend()).drive(task)


def types(store: Store, task: str) -> list[str]:
    return [e.type for e in store.events(task=task)]


def of[P](store: Store, task: str, payload_type: type[P]) -> list[P]:
    return [e.payload for e in store.events(task=task) if isinstance(e.payload, payload_type)]


def runs(store: Store, task: str) -> list[tuple[str, str, str | None]]:
    return [(r.stage, r.status, r.outcome) for r in store.runs(task)]


def last_line(store: Store, task: str) -> str:
    return timeline(store.events(task=task))[-1]


# ------------------------------------------------------------------ router


def test_route_first_matching_rule_wins() -> None:
    router = Router.model_validate(
        {
            "rules": [
                {"match": {"source": "github", "labels": ["bug"]}, "to": "triage"},
                {"match": {"labels": ["trivial"]}, "to": "implement"},
                {"match": {"source": "github"}, "to": "spec"},
            ],
            "default": "triage",
        }
    )
    assert route(router, "github", ["bug", "trivial"]) == ("triage", 0)
    assert route(router, "cli", ["bug", "trivial"]) == ("implement", 1)
    assert route(router, "github", ["docs"]) == ("spec", 2)
    assert route(router, "cli", ["docs"]) == ("triage", None)


def test_route_needs_all_labels() -> None:
    router = Router.model_validate(
        {"rules": [{"match": {"labels": ["a", "b"]}, "to": "x"}], "default": "y"}
    )
    assert route(router, "cli", ["a"]) == ("y", None)
    assert route(router, "cli", ["b", "a", "c"]) == ("x", 0)


# --------------------------------------------------------------- the path


def test_hello_default_path_completes(store: Store, hello: Factory) -> None:
    task = run_task(store, hello)
    assert (task.state, task.stage) == ("done", "deliver")
    assert runs(store, task.id) == [
        ("triage", "succeeded", "implement"),
        ("implement", "succeeded", "ready"),
        ("deliver", "succeeded", "delivered"),
    ]
    assert of(store, task.id, TaskRouted) == [TaskRouted(to="triage", rule=None)]
    assert of(store, task.id, TaskStateChanged) == [
        TaskStateChanged(state="done", reason="delivered")
    ]
    [deliverable] = store.deliverables(task.id)
    report = store.artifacts.read(deliverable.artifact or "")
    assert report.startswith(b"# Report")
    assert task.snapshot.encode() in report


def test_router_rule_and_actors(store: Store, hello: Factory) -> None:
    task = run_task(store, hello, labels=["Trivial"])
    assert task.state == "done"
    assert [r[0] for r in runs(store, task.id)] == ["implement", "deliver"]
    events = store.events(task=task.id)
    routed = [e for e in events if e.type == "task.routed"]
    assert [(e.actor, e.payload) for e in routed] == [
        ("router", TaskRouted(to="implement", rule=0))
    ]
    actors = {e.type: e.actor for e in events}
    assert actors["task.created"] == "cli"
    assert actors["run.started"] == actors["run.finished"] == "orchestrator"
    assert actors["artifact.created"] == "runner"


def test_run_finished_and_transition_are_one_append(store: Store, hello: Factory) -> None:
    task = run_task(store, hello, labels=["trivial"])
    tail = types(store, task.id)[-3:]
    assert tail == ["run.finished", "deliverable.created", "task.state_changed"]
    events = store.events(task=task.id)
    finished = next(e for e in events if e.type == "run.finished")
    following = events[events.index(finished) + 1]
    assert following.type == "stage.entered"
    assert following.at > finished.at  # one transaction, but each event has its own time


@pytest.mark.parametrize(
    ("outcome", "state", "deliverables"),
    [("needs_info", "needs_human", 0), ("not_actionable", "done", 0)],
)
def test_outcomes_lead_to_system_states(
    store: Store, hello: Factory, outcome: str, state: str, deliverables: int
) -> None:
    task = run_task(store, hello, FakeBackend({"triage": [outcome]}))
    assert (task.state, task.stage) == (state, "triage")
    assert of(store, task.id, TaskStateChanged) == [
        TaskStateChanged(state=state, reason=outcome)  # type: ignore[arg-type]
    ]
    assert len(store.deliverables(task.id)) == deliverables


def test_without_router_the_task_enters_the_start_stage(store: Store, loop: Factory) -> None:
    task = run_task(store, loop)
    assert task.state == "done"
    assert "task.routed" not in types(store, task.id)
    assert of(store, task.id, StageEntered)[0] == StageEntered(stage="implement")
    assert [r[0] for r in runs(store, task.id)] == ["implement", "review", "deliver"]


def test_advance_and_drive_stop_when_not_active(store: Store, hello: Factory) -> None:
    task = run_task(store, hello)
    orchestrator = Orchestrator(store, hello, FakeBackend())
    assert orchestrator.advance(task.id) is False
    assert orchestrator.drive(task.id) == store.task(task.id)


def test_run_request(store: Store, loop: Factory, clock: Clock) -> None:
    seen: list[RunRequest] = []

    class Recording(FakeBackend):
        def run(self, request: RunRequest) -> RunOutput:
            seen.append(request)
            clock.advance(2)
            return super().run(request)

    script = {"review": ["changes_required"]}
    task = run_task(store, loop, Recording(script))
    assert [(r.stage, r.attempt) for r in seen] == [
        ("implement", 1),
        ("review", 1),
        ("implement", 2),
        ("review", 2),
        ("deliver", 1),
    ]
    first = seen[0]
    assert (first.task, first.snapshot) == (task.id, task.snapshot)
    assert first.worker.name == "builder"
    assert first.model.model == "m1"
    assert first.prompt == "Prompt for builder.\n"
    assert [a.kind for a in first.inputs] == ["snapshot"]
    assert len(seen[-1].inputs) > len(first.inputs)
    timeouts = [r.timeout for r in seen]
    assert timeouts[0] > timedelta(minutes=9.99)
    assert timedelta(minutes=1.99) < timeouts[-1] < timedelta(minutes=2)


# ---------------------------------------------------------------- failures


def test_failed_run_is_retried(store: Store, hello: Factory) -> None:
    task = run_task(store, hello, FakeBackend({"implement": ["FAIL", "ready"]}), labels=["trivial"])
    assert task.state == "done"
    assert runs(store, task.id)[:2] == [
        ("implement", "failed", None),
        ("implement", "succeeded", "ready"),
    ]
    [failed, _, _] = store.runs(task.id)
    logs = [a for a in store.task_artifacts(task.id) if a.run == failed.id]
    assert [(a.kind, a.name) for a in logs] == [("log", "run.log")]


def test_timeout_and_undeclared_outcome(store: Store, hello: Factory) -> None:
    backend = FakeBackend({"implement": ["TIMEOUT", "INVALID", "ready"]})
    task = run_task(store, hello, backend, labels=["trivial"])
    assert task.state == "done"
    assert [r[1] for r in runs(store, task.id)[:2]] == ["timed_out", "failed"]
    invalid = store.runs(task.id)[1]
    assert invalid.result is not None  # result.json is kept even when it is refused
    [error] = [a for a in store.task_artifacts(task.id) if a.name == "result-error.txt"]
    assert error.run == invalid.id
    message = store.artifacts.read(error.digest).decode()
    assert "did not declare outcome 'undeclared'" in message


class Scripted:
    """A backend returning fixed output, for contract violations."""

    name = "scripted"

    def __init__(self, output: Callable[[RunRequest], RunOutput]) -> None:
        self._output = output

    def run(self, request: RunRequest) -> RunOutput:
        return self._output(request)


def result(outcome: str, *artifacts: dict[str, str]) -> bytes:
    return json.dumps({"outcome": outcome, "summary": "s", "artifacts": list(artifacts)}).encode()


REPORT = {"path": "report.md", "kind": "report", "mediaType": "text/markdown"}


def first_outcome(request: RunRequest) -> str:
    return next(iter(request.spec.outcomes))


VIOLATIONS: list[tuple[Callable[[RunRequest], RunOutput], str]] = [
    (lambda r: RunOutput(status="completed"), "wrote no result.json"),
    (
        lambda r: RunOutput(status="completed", result_json=b"not json"),
        "result.json is invalid",
    ),
    (
        lambda r: RunOutput(status="completed", result_json=b'{"outcome": "ready"}'),
        "result.json is invalid",
    ),
    (
        lambda r: RunOutput(status="completed", result_json=result(first_outcome(r), REPORT)),
        "missing ['report.md']",
    ),
    (
        lambda r: RunOutput(
            status="completed",
            result_json=result(first_outcome(r)),
            files={"extra.txt": b"x"},
        ),
        "not listed ['extra.txt']",
    ),
    (
        lambda r: RunOutput(
            status="completed",
            result_json=result(first_outcome(r), REPORT, REPORT),
            files={"report.md": b"x"},
        ),
        "lists a file twice",
    ),
    (
        lambda r: RunOutput(
            status="completed",
            result_json=result(first_outcome(r)),
            costs=[CostRecord(model="NOT A NAME", usd=1)],
        ),
        "could not be recorded",
    ),
]


@pytest.mark.parametrize(("output", "message"), VIOLATIONS)
def test_contract_violations_fail_the_run(
    store: Store, loop: Factory, output: Callable[[RunRequest], RunOutput], message: str
) -> None:
    task = run_task(store, loop, Scripted(output))
    assert task.state == "needs_human"
    assert runs(store, task.id) == [("implement", "failed", None)] * 3
    errors = [a for a in store.task_artifacts(task.id) if a.name == "result-error.txt"]
    assert len(errors) == 3
    assert message in store.artifacts.read(errors[0].digest).decode()
    assert store.task(task.id).cost_usd == 0  # type: ignore[union-attr]


def test_deliver_must_produce_its_report(store: Store, loop: Factory) -> None:
    def output(request: RunRequest) -> RunOutput:
        if request.stage != "deliver":
            return FakeBackend().run(request)
        outcome = "delivered" if request.attempt == 1 else "blocked"
        return RunOutput(status="completed", result_json=result(outcome))

    task = run_task(store, loop, Scripted(output))
    assert (task.state, task.stage) == ("needs_human", "deliver")
    assert runs(store, task.id)[-2:] == [
        ("deliver", "failed", None),
        ("deliver", "succeeded", "blocked"),  # a report is needed only on the way to done
    ]
    errors = [a for a in store.task_artifacts(task.id) if a.name == "result-error.txt"]
    assert "must deliver a report before 'done'" in store.artifacts.read(errors[0].digest).decode()


def test_reports_outside_deliverable_stages_are_not_deliverables(
    store: Store, loop: Factory
) -> None:
    def output(request: RunRequest) -> RunOutput:
        if request.stage == "deliver":
            return FakeBackend().run(request)
        data = result(first_outcome(request), REPORT)
        return RunOutput(status="completed", result_json=data, files={"report.md": b"r"})

    task = run_task(store, loop, Scripted(output))
    assert task.state == "done"
    reports = [a for a in store.task_artifacts(task.id) if a.kind == "report"]
    assert len(reports) == 3
    assert [d.artifact for d in store.deliverables(task.id)] == [reports[-1].digest]


def test_backend_exception_fails_the_run(
    store: Store, loop: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    def output(request: RunRequest) -> RunOutput:
        if request.attempt == 1:
            raise RuntimeError("boom")
        return FakeBackend().run(request)

    task = run_task(store, loop, Scripted(output))
    assert task.state == "done"
    first = store.runs(task.id)[0]
    assert first.status == "failed"
    [log] = [a for a in store.task_artifacts(task.id) if a.run == first.id]
    assert store.artifacts.read(log.digest) == b"RuntimeError: boom\n"
    assert "backend scripted failed" in caplog.text


# ------------------------------------------------------- limits and budgets


def test_max_runs_of_a_stage(store: Store, loop: Factory) -> None:
    task = run_task(store, loop, FakeBackend({"review": ["changes_required"] * 2}))
    assert (task.state, task.stage) == ("needs_human", "review")
    assert [r[0] for r in runs(store, task.id)] == [*["implement", "review"] * 2, "implement"]
    assert of(store, task.id, LimitExceeded) == [
        LimitExceeded(limit="max_runs", stage="review", maximum=2, observed=3)
    ]
    assert of(store, task.id, TaskStateChanged)[-1].reason == "max_runs"


def test_default_max_runs_per_stage(
    store: Store, write_factory: WriteFactory, loop_config: dict[str, Any]
) -> None:
    del loop_config["blueprint"]["stages"]["review"]["maxRuns"]
    factory = load_factory(write_factory(loop_config))
    task = run_task(store, factory, FakeBackend({"review": ["changes_required"] * 9}))
    assert of(store, task.id, LimitExceeded) == [
        LimitExceeded(limit="max_runs", stage="implement", maximum=3, observed=4)
    ]


def test_cost_budget(store: Store, loop: Factory) -> None:
    backend = FakeBackend({"review": ["changes_required"]}, cost_usd=0.4)
    task = run_task(store, loop, backend)
    assert task.state == "needs_human"
    assert task.cost_usd == pytest.approx(1.2)
    assert len(store.runs(task.id)) == 3
    assert of(store, task.id, LimitExceeded) == [
        LimitExceeded(limit="max_cost_usd", stage="review", maximum=1, observed=1.2)
    ]


def test_cost_spent_on_the_last_run_does_not_stop_completion(store: Store, loop: Factory) -> None:
    task = run_task(store, loop, FakeBackend(cost_usd=0.4))
    assert task.state == "done"
    assert task.cost_usd == pytest.approx(1.2)


def test_wall_time_budget(store: Store, loop: Factory, clock: Clock) -> None:
    class Slow(FakeBackend):
        def run(self, request: RunRequest) -> RunOutput:
            clock.advance(6)
            return super().run(request)

    task = run_task(store, loop, Slow())
    assert (task.state, task.stage) == ("needs_human", "deliver")
    [exceeded] = of(store, task.id, LimitExceeded)
    assert (exceeded.limit, exceeded.stage, exceeded.maximum) == ("max_wall_minutes", "deliver", 10)
    assert exceeded.observed == pytest.approx(12, abs=0.01)


# -------------------------------------------- recovery, cancel, refusals


def test_run_left_running_blocks_until_recovered(store: Store, loop: Factory) -> None:
    task = intake.submit(store, loop, "x")
    orchestrator = Orchestrator(store, loop, FakeBackend())
    orchestrator.advance(task)  # enters implement
    store.append(
        task,
        "orchestrator",
        RunStarted(
            run="run-0000000000000001", stage="implement", worker="builder", model="builder"
        ),
    )
    with pytest.raises(OrchestratorError, match="run run-0000000000000001 is in progress"):
        orchestrator.drive(task)
    assert recover(store, task) == ["run-0000000000000001"]
    assert recover(store, task) == []
    view = orchestrator.drive(task)
    assert view.state == "done"
    assert runs(store, task)[:2] == [
        ("implement", "failed", None),
        ("implement", "succeeded", "ready"),
    ]


def test_cancel(store: Store, hello: Factory) -> None:
    waiting = run_task(store, hello, FakeBackend({"triage": ["needs_info"]}))
    cancel(store, waiting.id, "human:paul")
    assert store.task(waiting.id).state == "cancelled"  # type: ignore[union-attr]
    with pytest.raises(OrchestratorError, match="already cancelled"):
        cancel(store, waiting.id, "cli")
    with pytest.raises(OrchestratorError, match="does not exist"):
        cancel(store, "task-0000000000000000", "cli")


def test_cancel_finishes_a_running_run(store: Store, loop: Factory) -> None:
    task = intake.submit(store, loop, "x")
    Orchestrator(store, loop, FakeBackend()).advance(task)
    run = "run-0000000000000002"
    store.append(
        task, "orchestrator", RunStarted(run=run, stage="implement", worker="w", model="m")
    )
    cancel(store, task, "cli")
    assert of(store, task, RunFinished) == [RunFinished(run=run, status="cancelled", outcome=None)]
    assert Orchestrator(store, loop, FakeBackend()).advance(task) is False


UNSUPPORTED: list[tuple[Callable[[dict[str, Any]], object], str]] = [
    (
        lambda c: c["blueprint"]["stages"]["review"].update(gate="human-approval"),
        "human gates come in Phase 2",
    ),
    (
        lambda c: (
            c["blueprint"]["stages"]["deliver"].update(deliverable=["pull-request"]),
            c["repositories"][0].update(access="branch-push"),
        ),
        "pull-request deliverables",
    ),
]


@pytest.mark.parametrize(("change", "message"), UNSUPPORTED)
def test_unsupported_configuration_is_refused(
    store: Store,
    write_factory: WriteFactory,
    loop_config: dict[str, Any],
    change: Callable[[dict[str, Any]], object],
    message: str,
) -> None:
    config = copy.deepcopy(loop_config)
    change(config)
    factory = load_factory(write_factory(config))
    assert unsupported(factory)
    with pytest.raises(OrchestratorError, match=message):
        Orchestrator(store, factory, FakeBackend())


def test_hello_is_supported(hello: Factory) -> None:
    assert unsupported(hello) == []


def test_task_of_another_factory_or_missing(store: Store, hello: Factory, loop: Factory) -> None:
    task = intake.submit(store, hello, "x")
    with pytest.raises(OrchestratorError, match="belongs to factory 'hello', not 'loop'"):
        Orchestrator(store, loop, FakeBackend()).advance(task)
    with pytest.raises(OrchestratorError, match="does not exist"):
        Orchestrator(store, hello, FakeBackend()).advance("task-0000000000000000")


def test_stage_missing_from_the_configuration(store: Store, loop: Factory) -> None:
    task = intake.submit(store, loop, "x")
    store.append(task, "orchestrator", StageEntered(stage="gone"))
    with pytest.raises(OrchestratorError, match="stage 'gone', which factory 'loop'"):
        Orchestrator(store, loop, FakeBackend()).advance(task)


# ---------------------------------------------------------------- replay


def test_replay_takes_the_same_path(store: Store, hello: Factory) -> None:
    backend = FakeBackend({"implement": ["FAIL", "ready"]}, cost_usd=0.1)
    original = run_task(store, hello, backend, labels=["Trivial"])
    copy_id = intake.replay(store, hello, original.id)
    replayed = Orchestrator(store, hello, backend).drive(copy_id)
    assert replayed.snapshot == original.snapshot
    assert timeline(store.events(task=copy_id)) == timeline(store.events(task=original.id))
    [created] = of(store, copy_id, TaskCreated)
    assert created.replay_of == original.id
    assert f"replay of {original.id}" in timeline(store.events(task=copy_id), ids=True)[0]
    assert not intake.config_changed(store, hello, original.id)


def test_replay_with_another_script_differs(store: Store, hello: Factory) -> None:
    original = run_task(store, hello)
    copy_id = intake.replay(store, hello, original.id)
    Orchestrator(store, hello, FakeBackend({"triage": ["needs_info"]})).drive(copy_id)
    assert timeline(store.events(task=copy_id)) != timeline(store.events(task=original.id))


def test_rebuilt_projections_equal_the_live_ones(
    store: Store, hello: Factory, loop: Factory
) -> None:
    run_task(store, hello, labels=["trivial"])
    run_task(store, loop, FakeBackend({"review": ["changes_required"] * 2}, cost_usd=0.1))
    run_task(store, hello, FakeBackend({"triage": ["needs_info"]}))
    before = [
        (t, store.runs(t.id), store.task_artifacts(t.id), store.deliverables(t.id))
        for t in store.tasks()
    ]
    store.rebuild_projections()
    after = [
        (t, store.runs(t.id), store.task_artifacts(t.id), store.deliverables(t.id))
        for t in store.tasks()
    ]
    assert after == before


# ---------------------------------------------------- fake script, timeline


def test_parse_and_check_script(hello: Factory) -> None:
    script = parse_script(["triage=implement", "implement = FAIL, ready"])
    assert script == {"triage": ["implement"], "implement": ["FAIL", "ready"]}
    assert check_script(script, hello) == []
    assert check_script({"nope": ["x"], "deliver": ["maybe"]}, hello) == [
        "'nope' is not a stage of factory 'hello'",
        "deliver: 'maybe' is not one of delivered, FAIL, TIMEOUT, INVALID",
    ]
    for bad in (["triage"], ["=x"], ["triage="], ["triage=a", "triage=b"]):
        with pytest.raises(ValueError, match=r"expected|twice"):
            parse_script(bad)


def test_timeline_describes_every_event_type() -> None:
    digest = "a" * 64
    run = "run-0123456789abcdef"
    samples = {
        "task.created": {"factory": "f", "source": "cli", "snapshot": digest},
        "task.routed": {"to": "s", "rule": 1},
        "stage.entered": {"stage": "s"},
        "run.started": {"run": run, "stage": "s", "worker": "w", "model": "m"},
        "run.finished": {"run": run, "status": "succeeded", "outcome": "ok", "result": digest},
        "gate.opened": {"gate": "gate-0123456789abcdef", "stage": "s", "kind": "human-approval"},
        "gate.decided": {"gate": "gate-0123456789abcdef", "decision": "approved", "human": "p"},
        "artifact.created": {
            "digest": digest,
            "kind": "log",
            "name": "a.txt",
            "media_type": "text/plain",
            "size": 1,
        },
        "cost.recorded": {"run": run, "model": "m", "usd": 0.5},
        "limit.exceeded": {"limit": "max_runs", "maximum": 2, "observed": 3},
        "task.state_changed": {"state": "done", "reason": "ok"},
        "deliverable.created": {"kind": "pull-request", "url": "https://example.org/pr/1"},
        "redaction.applied": {
            "run": run,
            "target": "inputs",
            "policy": "external",
            "counts": {"id.email": 2, "secret.jwt": 1},
            "withheld": 1,
        },
    }
    assert set(samples) == set(PAYLOAD_TYPES)
    at = datetime(2026, 12, 17, tzinfo=UTC)
    events = [
        Event(
            seq, str(seq), "task-0123456789abcdef", "system", at, PAYLOAD_TYPES[t].model_validate(p)
        )
        for seq, (t, p) in enumerate(samples.items(), start=1)
    ]
    lines = timeline(events, ids=True)
    assert all(line.split("  ", 1)[1] not in PAYLOAD_TYPES for line in lines)
    assert "routed    → s (rule 1)" in lines[1]
    assert lines[4].endswith(f"run       s succeeded  outcome ok  [{run}]")
    assert "deliver   pull-request  https://example.org/pr/1" in lines[-2]
    assert lines[-1].endswith(
        f"redact    inputs (external)  id.email 2, secret.jwt 1  withheld 1  [{run}]"
    )
