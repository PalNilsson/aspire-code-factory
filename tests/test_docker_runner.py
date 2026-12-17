"""DockerRunner: arguments and parsing without Docker; the real thing when asked.

Set ACF_TEST_SANDBOX_IMAGE to an image whose entry point is ``acf`` (e.g. the
one scripts/build-images.sh prints) to run the integration tests against a
local Docker engine. Their data goes under build/ in the repository, which
the engine must be able to mount (with Colima: under $HOME; pytest's own
temporary directory is not), or under ACF_TEST_SANDBOX_DIR.
"""

import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from aspire_cf import intake
from aspire_cf.config import Factory, load_factory
from aspire_cf.orchestrator import FakeBackend, Orchestrator, RunRequest
from aspire_cf.repos import RepoCache, resolve_head
from aspire_cf.runner import DockerRunner, RunnerError, SandboxBackend, SandboxSpec, run_arguments
from aspire_cf.sandbox import ENV_FAKE_STEP
from aspire_cf.store import RunStarted, StageEntered, Store, new_run_id

IMAGE = os.environ.get("ACF_TEST_SANDBOX_IMAGE", "")
ROOT = Path(__file__).resolve().parents[1]


def spec(tmp_path: Path, **overrides: object) -> SandboxSpec:
    values: dict[str, object] = {
        "run": "run-0123456789abcdef",
        "task": "task-0123456789abcdef",
        "image": "img:1",
        "command": ("sandbox", "fake"),
        "inputs": tmp_path / "in",
        "outputs": tmp_path / "out",
        "workspace": tmp_path / "ws",
        "home": tmp_path / "home",
        "workdir": "/workspace/repo",
        "env": {"A": "1"},
    }
    values.update(overrides)
    return SandboxSpec(**values)  # type: ignore[arg-type]


def test_run_arguments(tmp_path: Path) -> None:
    args = run_arguments(spec(tmp_path), uid=501)
    joined = " ".join(args)
    for expected in (
        "--name acf-run-0123456789abcdef",
        "--label acf.run=run-0123456789abcdef",
        "--label acf.task=task-0123456789abcdef",
        "--pull never",
        "--user 501:0",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges:true",
        "--network none",
        "--cpus 2",
        "--memory 4g",
        "--pids-limit 512",
        "--tmpfs /tmp:size=512m,mode=1777",
        f"--mount type=bind,source={tmp_path / 'in'},target=/inputs,readonly",
        f"--mount type=bind,source={tmp_path / 'out'},target=/outputs",
        f"--mount type=bind,source={tmp_path / 'ws'},target=/workspace",
        "--workdir /workspace/repo",
        "--env HOME=/tmp",
        "--env GIT_CONFIG_KEY_0=safe.directory",
        "--env A=1",
    ):
        assert expected in joined
    assert args[0] == "run"
    assert args[-3:] == ["img:1", "sandbox", "fake"]
    assert "--privileged" not in args
    assert not [a for a in args if a.startswith(("--network=host", "-p", "--publish"))]


def test_paths_that_break_mount_syntax_are_refused(tmp_path: Path) -> None:
    with pytest.raises(RunnerError, match="not allowed in paths"):
        run_arguments(spec(tmp_path, outputs=tmp_path / "a,b"), uid=501)


def test_never_root() -> None:
    with pytest.raises(RunnerError, match="must not run as root"):
        DockerRunner(uid=0)


FAKE_DOCKER = """#!/bin/sh
echo "$@" >> "$(dirname "$0")/calls"
case "$1" in
  version) echo 29.0 ;;
  image) [ "$5" = present:1 ] || { echo "no such image" >&2; exit 1; } ;;
  inspect) echo "${FAKE_STATE:-exited 3}" ;;
  logs) echo "to stdout"; echo "to stderr" >&2 ;;
  kill|rm) exit 1 ;;
esac
"""


@pytest.fixture
def fake_docker(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "docker"
    path.parent.mkdir()
    path.write_text(FAKE_DOCKER, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_runner_commands(fake_docker: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = DockerRunner(str(fake_docker), uid=501)
    runner.check(None)
    runner.check("present:1")
    with pytest.raises(RunnerError, match="not available locally"):
        runner.check("absent:1")
    assert runner.status("run-1").exit_code == 3
    monkeypatch.setenv("FAKE_STATE", "running 0")
    assert runner.status("run-1").running
    assert runner.logs("run-1") == b"to stdout\nto stderr\n"
    runner.cancel("run-1")  # errors from kill and rm are ignored
    runner.cleanup("run-1")
    calls = (fake_docker.parent / "calls").read_text(encoding="utf-8").splitlines()
    assert calls[-2:] == ["kill acf-run-1", "rm --force acf-run-1"]


def test_missing_docker() -> None:
    with pytest.raises(RunnerError):
        DockerRunner("/nonexistent/docker", uid=501).check(None)


# ------------------------------------------------- with a real engine


needs_image = pytest.mark.skipif(not IMAGE, reason="ACF_TEST_SANDBOX_IMAGE is not set")


@pytest.fixture
def mountable() -> Iterator[Path]:
    """A directory the container engine can mount."""
    base = Path(os.environ.get("ACF_TEST_SANDBOX_DIR") or ROOT / "build")
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="docker-test-", dir=base))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def store(mountable: Path) -> Iterator[Store]:
    with Store.open(mountable / "data") as s:
        yield s


def backend(
    store: Store, factory: Factory, data: Path, script: dict[str, list[str]]
) -> SandboxBackend:
    fake = FakeBackend(script)
    return SandboxBackend(
        store,
        factory,
        DockerRunner(),
        image=IMAGE,
        command=("sandbox", "fake"),
        runs_dir=data / "runs",
        repos=RepoCache(data / "repos"),
        environment=lambda request: {ENV_FAKE_STEP: fake.step(request)},
        poll_seconds=0.2,
    )


def containers(task: str) -> str:
    done = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=acf.task={task}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@needs_image
def test_task_in_docker_sandboxes(store: Store, local_hello: Path, mountable: Path) -> None:
    factory = load_factory(local_hello)
    DockerRunner().check(IMAGE)
    task = intake.submit(store, factory, "Fix it", pin=resolve_head)
    sandboxes = backend(store, factory, mountable / "data", {"implement": ["FAIL", "ready"]})
    view = Orchestrator(store, factory, sandboxes).drive(task)
    assert view.state == "done"
    assert [r.status for r in store.runs(task)] == ["succeeded", "failed", "succeeded", "succeeded"]
    [report] = [a for a in store.task_artifacts(task) if a.name == "report.md"]
    sha = resolve_head(load_factory(local_hello).config.repositories[0].url)
    assert f"Workspace aspire-code-factory: {sha}" in store.artifacts.read(report.digest).decode()
    assert containers(task) == ""
    assert list((mountable / "data" / "runs").iterdir()) == []


@needs_image
def test_docker_timeout(store: Store, local_hello: Path, mountable: Path) -> None:
    factory = load_factory(local_hello)
    task = intake.submit(store, factory, "x", pin=resolve_head)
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
    request = RunRequest(
        task=task,
        run=run,
        stage="triage",
        attempt=1,
        spec=stage,
        worker=factory.workers[stage.worker],
        model=factory.config.models.profiles[stage.model],
        prompt=factory.prompts["triage"],
        snapshot=store.task(task).snapshot,  # type: ignore[union-attr]
        inputs=tuple(store.task_artifacts(task)),
        timeout=timedelta(seconds=3),
    )
    output = backend(store, factory, mountable / "data", {"triage": ["TIMEOUT"]}).run(request)
    assert output.status == "timed_out"
    assert containers(task) == ""


def test_unmountable_path_gets_a_hint(fake_docker: Path, tmp_path: Path) -> None:
    message = "invalid mount config: bind source path does not exist: /x"
    fake_docker.write_text(f"#!/bin/sh\necho '{message}' >&2\nexit 125\n", encoding="utf-8")
    with pytest.raises(RunnerError, match="put ACF_DATA_DIR under a directory it mounts"):
        DockerRunner(str(fake_docker), uid=501).start(spec(tmp_path))
