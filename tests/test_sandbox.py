import json
import os
import stat
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aspire_cf import intake
from aspire_cf.config import Factory, load_factory
from aspire_cf.orchestrator import FakeBackend, Orchestrator, RunRequest
from aspire_cf.repos import RepoCache, resolve_head
from aspire_cf.runner import (
    OutputError,
    ProcessRunner,
    RunnerError,
    SandboxBackend,
    SandboxSpec,
    SandboxStatus,
    collect_outputs,
    sandbox_unsupported,
)
from aspire_cf.runner import backend as backend_module
from aspire_cf.runner import outputs as outputs_module
from aspire_cf.sandbox import ENV_FAKE_STEP, SandboxTask
from aspire_cf.store import (
    RedactionApplied,
    RunStarted,
    StageEntered,
    Store,
    TaskView,
    new_run_id,
)

Git = Callable[..., str]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store.open(tmp_path / "data") as s:
        yield s


@pytest.fixture
def factory(local_hello: Path) -> Factory:
    return load_factory(local_hello)


# ---------------------------------------------------------------- outputs


@pytest.fixture
def outputs(tmp_path: Path) -> Path:
    path = tmp_path / "outputs"
    (path / "artifacts").mkdir(parents=True)
    return path


def test_collect_outputs(outputs: Path) -> None:
    (outputs / "result.json").write_bytes(b"{}")
    (outputs / "artifacts" / "b.txt").write_bytes(b"b")
    (outputs / "artifacts" / "a.txt").write_bytes(b"a")
    assert collect_outputs(outputs) == (b"{}", {"a.txt": b"a", "b.txt": b"b"})


def test_collect_outputs_without_result_or_artifacts(outputs: Path) -> None:
    assert collect_outputs(outputs) == (None, {})
    (outputs / "artifacts").rmdir()
    assert collect_outputs(outputs) == (None, {})


def test_symlinks_are_never_followed(outputs: Path, tmp_path: Path) -> None:
    secret = tmp_path / "host-secret"
    secret.write_text("do not read", encoding="utf-8")
    (outputs / "result.json").symlink_to(secret)
    with pytest.raises(OutputError, match=r"result\.json is a symbolic link"):
        collect_outputs(outputs)
    (outputs / "result.json").unlink()
    (outputs / "artifacts" / "x.txt").symlink_to(secret)
    with pytest.raises(OutputError, match=r"x\.txt is a symbolic link"):
        collect_outputs(outputs)


def test_artifacts_directory_may_not_be_a_link(outputs: Path, tmp_path: Path) -> None:
    (outputs / "artifacts").rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "passwd").write_text("x", encoding="utf-8")
    (outputs / "artifacts").symlink_to(elsewhere)
    with pytest.raises(OutputError, match="artifacts is not a directory"):
        collect_outputs(outputs)


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_only_regular_files(outputs: Path, kind: str) -> None:
    target = outputs / "artifacts" / "odd"
    if kind == "directory":
        target.mkdir()
    else:
        os.mkfifo(target)
    with pytest.raises(OutputError, match="odd is not a regular file"):
        collect_outputs(outputs)


def test_size_and_count_limits(outputs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outputs_module, "MAX_FILE_BYTES", 4)
    (outputs / "artifacts" / "big.txt").write_bytes(b"12345")
    with pytest.raises(OutputError, match=r"big\.txt is larger than 4 bytes"):
        collect_outputs(outputs)
    (outputs / "artifacts" / "big.txt").write_bytes(b"1234")
    (outputs / "artifacts" / "more.txt").write_bytes(b"1234")
    monkeypatch.setattr(outputs_module, "MAX_TOTAL_BYTES", 6)
    with pytest.raises(OutputError, match="artifacts are larger than 6 bytes"):
        collect_outputs(outputs)
    monkeypatch.setattr(outputs_module, "MAX_ARTIFACTS", 1)
    with pytest.raises(OutputError, match="2 files in artifacts; at most 1"):
        collect_outputs(outputs)


# ------------------------------------------------- backend, process runner


def sandbox_backend(
    store: Store,
    factory: Factory,
    tmp_path: Path,
    runner: Any = None,
    script: dict[str, list[str]] | None = None,
) -> SandboxBackend:
    fake = FakeBackend(script or {})
    return SandboxBackend(
        store,
        factory,
        runner or ProcessRunner(),
        image="local",
        command=("sandbox", "fake"),
        runs_dir=tmp_path / "data" / "runs",
        repos=RepoCache(tmp_path / "data" / "repos"),
        environment=lambda request: {ENV_FAKE_STEP: fake.step(request)},
        poll_seconds=0.02,
    )


def submit(store: Store, factory: Factory, **kwargs: Any) -> str:
    return intake.submit(store, factory, "Fix the README", pin=resolve_head, **kwargs)


def run_task(store: Store, factory: Factory, backend: SandboxBackend, **kwargs: Any) -> TaskView:
    return Orchestrator(store, factory, backend).drive(submit(store, factory, **kwargs))


def artifact_text(store: Store, task: str, name: str) -> list[str]:
    return [
        store.artifacts.read(a.digest).decode()
        for a in store.task_artifacts(task)
        if a.name == name
    ]


def test_task_runs_in_process_sandboxes(
    store: Store, factory: Factory, tmp_path: Path, git_repo: Path, run_git: Git
) -> None:
    task = run_task(store, factory, sandbox_backend(store, factory, tmp_path))
    assert task.state == "done"
    assert [(r.stage, r.outcome) for r in store.runs(task.id)] == [
        ("triage", "implement"),
        ("implement", "ready"),
        ("deliver", "delivered"),
    ]
    [report] = artifact_text(store, task.id, "report.md")
    sha = run_git("rev-parse", "HEAD", cwd=git_repo)
    assert f"- Workspace aspire-code-factory: {sha}" in report
    assert "- Request: 14 characters" in report
    assert "- Inputs: 4 artifacts" in report  # two result.json and two run.log
    logs = artifact_text(store, task.id, "run.log")
    assert logs[0].startswith("runner process  image local  ")
    assert "fake agent: triage attempt 1, step implement" in logs[0]
    assert list((tmp_path / "data" / "runs").iterdir()) == []  # run directories removed


def test_fail_and_invalid_in_the_sandbox(store: Store, factory: Factory, tmp_path: Path) -> None:
    backend = sandbox_backend(store, factory, tmp_path, script={"triage": ["FAIL", "INVALID"]})
    task = run_task(store, factory, backend)
    assert [r.status for r in store.runs(task.id)[:2]] == ["failed", "failed"]
    assert "exit code 1" in artifact_text(store, task.id, "run.log")[0]
    assert "failing as scripted" in artifact_text(store, task.id, "run.log")[0]
    [error] = artifact_text(store, task.id, "result-error.txt")
    assert "did not declare outcome 'undeclared'" in error
    assert task.state == "done"


def request_for(store: Store, factory: Factory, task: str, timeout: float) -> RunRequest:
    """A triage run as the orchestrator would start it."""
    stage = factory.config.blueprint.stages["triage"]
    run = new_run_id()
    store.append_all(
        task,
        "orchestrator",
        [
            StageEntered(stage="triage"),
            RunStarted(run=run, stage="triage", worker=stage.worker, model=stage.model),
        ],
    )
    view = store.task(task)
    assert view is not None
    return RunRequest(
        task=task,
        run=run,
        stage="triage",
        attempt=1,
        spec=stage,
        worker=factory.workers[stage.worker],
        model=factory.config.models.profiles[stage.model],
        prompt=factory.prompts["triage"],
        snapshot=view.snapshot,
        inputs=tuple(store.task_artifacts(task)),
        timeout=timedelta(seconds=timeout),
    )


def test_timeout_stops_the_sandbox(store: Store, factory: Factory, tmp_path: Path) -> None:
    backend = sandbox_backend(store, factory, tmp_path, script={"triage": ["TIMEOUT"]})
    output = backend.run(request_for(store, factory, submit(store, factory), timeout=1))
    assert output.status == "timed_out"
    assert output.log is not None
    assert b"timed out after 1 s" in output.log
    assert b"step TIMEOUT" in output.log


def test_unpinned_task_cannot_run_in_a_sandbox(
    store: Store, factory: Factory, tmp_path: Path
) -> None:
    task = intake.submit(store, factory, "x")  # no pin
    backend = sandbox_backend(store, factory, tmp_path)
    with pytest.raises(RunnerError, match="no pinned commit for aspire-code-factory"):
        backend.run(request_for(store, factory, task, timeout=5))
    assert list((tmp_path / "data" / "runs").iterdir()) == []


def test_workers_with_secrets_or_egress_are_refused(
    tmp_path: Path, local_hello: Path, store: Store
) -> None:
    worker = local_hello / "workers" / "builder.md"
    worker.write_text(
        "---\nbackend: coding-agent\nsecrets: [GITHUB_TOKEN]\negress: [pypi.org]\n---\nRole.\n",
        encoding="utf-8",
    )
    factory = load_factory(local_hello)
    assert sandbox_unsupported(factory) == [
        "worker 'builder': sandboxes hold no credentials (D28)",
        "worker 'builder': sandbox egress comes with the model gateway",
    ]
    with pytest.raises(RunnerError, match="no credentials"):
        sandbox_backend(store, factory, tmp_path)


# ------------------------------------------- what a sandbox sees and leaves


class ScriptedRunner:
    """Acts as the sandbox itself: ``action`` gets the spec and returns an exit code."""

    name = "scripted"

    def __init__(self, action: Callable[[SandboxSpec], int]) -> None:
        self._action = action
        self.specs: list[SandboxSpec] = []
        self.cleaned: list[str] = []
        self._codes: dict[str, int] = {}

    def check(self, image: str | None) -> None:
        pass

    def start(self, spec: SandboxSpec) -> None:
        self.specs.append(spec)
        self._codes[spec.run] = self._action(spec)

    def status(self, run: str) -> SandboxStatus:
        return SandboxStatus(running=False, exit_code=self._codes[run])

    def logs(self, run: str) -> bytes:
        return b"sandbox says hi\n"

    def cancel(self, run: str) -> None:
        pass

    def cleanup(self, run: str) -> None:
        self.cleaned.append(run)


def agent(spec: SandboxSpec) -> dict[str, Any]:
    """Read task.json and answer like the fake agent would, from the host side."""
    task: dict[str, Any] = json.loads((spec.inputs / "task.json").read_text(encoding="utf-8"))
    return task


def test_inputs_layout(store: Store, factory: Factory, tmp_path: Path, git_repo: Path) -> None:
    seen: list[dict[str, Any]] = []

    def action(spec: SandboxSpec) -> int:
        task = agent(spec)
        seen.append(task)
        SandboxTask.model_validate(task)
        assert (spec.inputs / "request.md").read_text(encoding="utf-8") == "Fix the README"
        assert (spec.inputs / "prompt.md").read_text(encoding="utf-8").strip()
        assert (spec.inputs / "role.md").read_text(encoding="utf-8").strip()
        for item in task["artifacts"]:
            assert (spec.inputs / item["file"]).is_file()
        assert (spec.workspace / "aspire-code-factory" / "README.md").exists()
        for path in (spec.outputs, spec.workspace / "aspire-code-factory"):
            assert path.stat().st_mode & stat.S_IWGRP  # group 0 may write
        outcome = next(iter(task["outcomes"]))
        result = {"outcome": outcome, "summary": "ok"}
        if "report" in task["deliverable"]:
            (spec.outputs / "artifacts" / "report.md").write_text("r", encoding="utf-8")
            result["artifacts"] = [
                {"path": "report.md", "kind": "report", "mediaType": "text/markdown"}
            ]
        (spec.outputs / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return 0

    runner = ScriptedRunner(action)
    task = run_task(
        store, factory, sandbox_backend(store, factory, tmp_path, runner), labels=["trivial"]
    )
    assert task.state == "done"
    implement, deliver = seen
    assert implement["format"] == "acf.sandbox/v0"
    assert (implement["stage"], implement["attempt"], implement["worker"]) == (
        "implement",
        1,
        "builder",
    )
    assert implement["model"] == {
        "profile": "claude",
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "family": "anthropic",
        "dataPolicy": "external",
    }
    assert implement["repositories"] == [
        {
            "id": "aspire-code-factory",
            "url": git_repo.as_uri(),
            "sha": resolve_head(git_repo.as_uri()),
            "path": "aspire-code-factory",
        }
    ]
    assert implement["artifacts"] == []
    assert [(a["kind"], a["stage"]) for a in deliver["artifacts"]] == [
        ("result", "implement"),
        ("log", "implement"),
    ]
    assert deliver["artifacts"][0]["file"] == "artifacts/000-result.json"
    assert runner.specs[0].workdir == "/workspace/aspire-code-factory"
    assert runner.specs[0].env == {ENV_FAKE_STEP: "ready"}
    assert runner.cleaned == [s.run for s in runner.specs]


def test_hostile_outputs_fail_the_run(store: Store, factory: Factory, tmp_path: Path) -> None:
    def action(spec: SandboxSpec) -> int:
        (spec.outputs / "result.json").symlink_to("/etc/passwd")
        return 0

    backend = sandbox_backend(store, factory, tmp_path, ScriptedRunner(action))
    task = run_task(store, factory, backend)
    assert task.state == "needs_human"
    assert {r.status for r in store.runs(task.id)} == {"failed"}
    log = artifact_text(store, task.id, "run.log")[0]
    assert "outputs refused: result.json is a symbolic link" in log
    assert "sandbox says hi" in log


def test_nonzero_exit_keeps_result_but_fails(
    store: Store, factory: Factory, tmp_path: Path
) -> None:
    def action(spec: SandboxSpec) -> int:
        (spec.outputs / "result.json").write_text('{"outcome": "implement", "summary": "s"}')
        (spec.outputs / "artifacts" / "x.txt").write_text("x")
        return 3

    backend = sandbox_backend(store, factory, tmp_path, ScriptedRunner(action))
    task = submit(store, factory)
    output = backend.run(request_for(store, factory, task, timeout=5))
    assert output.status == "failed"
    assert output.result_json is not None
    assert output.files == {}


def test_read_only_leftovers_are_removed(store: Store, factory: Factory, tmp_path: Path) -> None:
    def action(spec: SandboxSpec) -> int:
        locked = spec.workspace / "locked"
        (locked / "inner").mkdir(parents=True)
        (locked / "inner" / "f").write_text("x")
        (locked / "inner").chmod(0o500)
        locked.chmod(0o500)
        return 1

    backend = sandbox_backend(store, factory, tmp_path, ScriptedRunner(action))
    task = submit(store, factory)
    request = request_for(store, factory, task, timeout=5)
    leftover = tmp_path / "data" / "runs" / request.run
    leftover.mkdir(parents=True)  # from an interrupted attempt
    assert backend.run(request).status == "failed"
    assert list((tmp_path / "data" / "runs").iterdir()) == []


def test_runner_that_cannot_start(store: Store, factory: Factory, tmp_path: Path) -> None:
    class Broken(ScriptedRunner):
        def start(self, spec: SandboxSpec) -> None:
            raise RunnerError("engine is down")

    task = run_task(store, factory, sandbox_backend(store, factory, tmp_path, Broken(lambda s: 0)))
    assert task.state == "needs_human"
    assert "RunnerError: engine is down" in artifact_text(store, task.id, "run.log")[0]


def test_inputs_are_capped(
    store: Store, factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = submit(store, factory)
    store.add_artifact(task, "cli", b"x" * 20, kind="note", name="n.txt", media_type="text/plain")
    monkeypatch.setattr(backend_module, "MAX_INPUT_BYTES", 10)
    backend = sandbox_backend(store, factory, tmp_path, ScriptedRunner(lambda s: 0))
    with pytest.raises(RunnerError, match="exceed 10 bytes"):
        backend.run(request_for(store, factory, task, timeout=5))


def test_discard_removes_a_lost_run(store: Store, factory: Factory, tmp_path: Path) -> None:
    runner = ScriptedRunner(lambda s: 0)
    backend = sandbox_backend(store, factory, tmp_path, runner)
    lost = tmp_path / "data" / "runs" / "run-00000000000000ff" / "workspace"
    lost.mkdir(parents=True)
    backend.discard("run-00000000000000ff")
    assert runner.cleaned == ["run-00000000000000ff"]
    assert not lost.parent.exists()


def test_task_file_from_a_newer_factory_is_still_read() -> None:
    task: dict[str, Any] = {
        "task": "task-0123456789abcdef",
        "run": "run-0123456789abcdef",
        "stage": "triage",
        "attempt": 1,
        "outcomes": {"done": "Done."},
        "deliverable": [],
        "worker": "w",
        "backend": "coding-agent",
        "model": {
            "profile": "p",
            "provider": "anthropic",
            "model": "m",
            "family": "f",
            "dataPolicy": "external",
            "addedLater": 1,
        },
        "timeoutSeconds": 60,
        "snapshot": "a" * 64,
        "somethingNew": {"x": 1},
    }
    assert SandboxTask.model_validate(task).stage == "triage"


SECRET = "ghp_" + "Zx9" * 12
REQUEST = f"Fix it. Contact jane.doe@example.org; token {SECRET}"


def test_inputs_are_redacted_by_the_stage_data_policy(
    store: Store, factory: Factory, tmp_path: Path
) -> None:
    seen: dict[str, str] = {}

    def action(spec: SandboxSpec) -> int:
        task = agent(spec)
        seen[task["stage"]] = (spec.inputs / "request.md").read_text(encoding="utf-8")
        seen[task["stage"] + "-artifacts"] = "".join(
            (spec.inputs / a["file"]).read_text(encoding="utf-8") for a in task["artifacts"]
        )
        outcome = next(iter(task["outcomes"]))
        result: dict[str, Any] = {"outcome": outcome, "summary": f"saw {SECRET}"}
        if "report" in task["deliverable"]:
            (spec.outputs / "artifacts" / "report.md").write_text("r", encoding="utf-8")
            result["artifacts"] = [
                {"path": "report.md", "kind": "report", "mediaType": "text/markdown"}
            ]
        (spec.outputs / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return 0

    backend = sandbox_backend(store, factory, tmp_path, ScriptedRunner(action))
    task = intake.submit(store, factory, REQUEST, pin=resolve_head)
    view = Orchestrator(store, factory, backend).drive(task)
    assert view.state == "done"
    # triage uses the local (internal) model: secrets out, identifiers kept
    assert seen["triage"] == "Fix it. Contact jane.doe@example.org; token <GITHUB_TOKEN_1>"
    # implement uses Claude (external): identifiers out as well
    assert seen["implement"] == "Fix it. Contact <EMAIL_1>; token <GITHUB_TOKEN_1>"
    # earlier artifacts (triage's result.json repeats the secret) are redacted too
    assert SECRET not in seen["implement-artifacts"]
    assert "<GITHUB_TOKEN_1>" in seen["implement-artifacts"]
    events = [e for e in store.events(task=task) if e.type == "redaction.applied"]
    assert [(e.actor, e.payload.policy) for e in events] == [  # type: ignore[attr-defined]
        ("runner", "internal"),
        ("runner", "external"),
        ("runner", "internal"),
    ]
    payloads = [e.payload for e in events]
    assert isinstance(payloads[1], RedactionApplied)
    assert payloads[1].counts == {"secret.github_token": 2, "id.email": 1}
    assert SECRET not in json.dumps([p.model_dump() for p in payloads])


def test_binary_artifacts_are_withheld(store: Store, factory: Factory, tmp_path: Path) -> None:
    task = submit(store, factory)
    store.add_artifact(
        task, "cli", b"\x89PNG\r\n\x1a\n\x00", kind="other", name="plot.png", media_type="image/png"
    )
    store.add_artifact(task, "cli", b"notes", kind="note", name="n.txt", media_type="text/plain")
    seen: list[dict[str, Any]] = []

    def action(spec: SandboxSpec) -> int:
        seen.append(agent(spec))
        return 1

    runner = ScriptedRunner(action)
    sandbox_backend(store, factory, tmp_path, runner).run(request_for(store, factory, task, 5))
    assert seen[0]["withheld"] == ["plot.png"]
    assert [a["name"] for a in seen[0]["artifacts"]] == ["n.txt"]
    [event] = [e for e in store.events(task=task) if e.type == "redaction.applied"]
    assert event.payload.withheld == 1  # type: ignore[attr-defined]
