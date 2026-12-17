import json
from pathlib import Path

import pytest

from aspire_cf import __version__, cli
from aspire_cf.store import StageEntered, Store, TaskCreated, TaskRouted, new_task_id


def test_version(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ACF_BUILD_COMMIT", raising=False)
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out == f"aspire-cf {__version__} (commit unknown)\n"


def test_serve_refuses_to_start_without_token(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ACF_API_TOKEN_FILE", raising=False)
    monkeypatch.delenv("ACF_API_TOKEN", raising=False)
    assert cli.main(["serve"]) == 2
    assert "ACF_API_TOKEN_FILE is not set" in capsys.readouterr().err


def test_command_required() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


def test_serve_refuses_to_start_without_a_usable_store(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    token_file: Path,
    tmp_path: Path,
) -> None:
    (tmp_path / "not-a-dir").write_text("x", encoding="utf-8")
    monkeypatch.setenv("ACF_API_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("ACF_DATA_DIR", str(tmp_path / "not-a-dir"))
    assert cli.main(["serve"]) == 2
    assert "store error" in capsys.readouterr().err


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data"
    monkeypatch.setenv("ACF_DATA_DIR", str(path))
    monkeypatch.delenv("ACF_API_TOKEN_FILE", raising=False)  # store commands need no token
    return path


def _two_tasks(data_dir: Path) -> list[str]:
    tasks = [new_task_id(), new_task_id()]
    with Store.open(data_dir) as store:
        snapshot = store.artifacts.put(b"{}")
        for task in tasks:
            store.append_all(
                task,
                "trigger:cli",
                [
                    TaskCreated(factory="hello", source="cli", snapshot=snapshot),
                    TaskRouted(to="triage", rule=None),
                    StageEntered(stage="triage"),
                ],
            )
    return tasks


def test_store_events_prints_json_lines(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    first, _ = _two_tasks(data_dir)
    assert cli.main(["store", "events"]) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["seq"] for r in records] == list(range(1, 7))
    assert records[0]["type"] == "task.created"
    assert records[1]["payload"] == {"to": "triage", "rule": None}

    assert cli.main(["store", "events", "--task", first, "--after", "1"]) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r["seq"], r["task"]) for r in records] == [(2, first), (3, first)]


def test_store_rebuild(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    tasks = _two_tasks(data_dir)
    assert cli.main(["store", "rebuild"]) == 0
    assert "rebuilt from 6 events" in capsys.readouterr().out
    with Store.open(data_dir) as store:
        assert sorted(t.id for t in store.tasks()) == sorted(tasks)


def test_store_command_reports_a_bad_store(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    data_dir.mkdir()
    (data_dir / "factory.db").write_bytes(b"garbage" * 100)
    assert cli.main(["store", "events"]) == 1
    assert "store error" in capsys.readouterr().err


HELLO = str(Path(__file__).resolve().parents[1] / "examples" / "hello")


def _task_ids(out: str) -> list[str]:
    return [line.split()[0] for line in out.splitlines() if line.startswith("task-")]


def test_task_submit_runs_to_done(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    code = cli.main(
        ["task", "submit", HELLO, "--text", "Fix it", "--label", "Trivial", "--backend", "fake"]
    )
    out = capsys.readouterr().out
    assert code == 0
    [task] = _task_ids(out)
    assert f"{task}  done  stage deliver" in out
    assert "routed    → implement (rule 0)" in out
    assert "state     done (delivered)" in out

    assert cli.main(["task", "show", task]) == 0
    shown = capsys.readouterr().out
    assert "[run-" in shown  # show includes run ids and times
    assert cli.main(["task", "list", "--state", "done"]) == 0
    assert _task_ids(capsys.readouterr().out) == [task]


def test_task_submit_from_file_with_script_and_cost(
    capsys: pytest.CaptureFixture[str], data_dir: Path, tmp_path: Path
) -> None:
    request = tmp_path / "request.md"
    request.write_text("A bigger change\n", encoding="utf-8")
    argv = ["task", "submit", HELLO, "--file", str(request), "--backend", "fake"]
    argv += ["--fake", "implement=FAIL,FAIL,FAIL", "--fake-cost", "0.25"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "needs_human  stage implement  cost $1.0000" in out
    assert "limit     max_runs in implement  maximum 3  observed 4" in out


def test_task_submit_without_running_then_run(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    argv = ["task", "submit", HELLO, "--text", "x", "--no-run", "--backend", "fake"]
    assert cli.main(argv) == 0
    [task] = _task_ids(capsys.readouterr().out)
    assert cli.main(["task", "list", "--state", "active"]) == 0
    assert _task_ids(capsys.readouterr().out) == [task]
    assert cli.main(["task", "run", task, HELLO, "--backend", "fake", "--recover"]) == 0
    assert f"{task}  done" in capsys.readouterr().out


def test_task_replay(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    argv = ["task", "submit", HELLO, "--text", "x", "--backend", "fake"]
    assert cli.main([*argv, "--fake", "triage=FAIL,implement"]) == 0
    [task] = _task_ids(capsys.readouterr().out)

    assert (
        cli.main(["task", "replay", task, HELLO, "--backend", "fake", "--fake", "triage=FAIL"]) == 0
    )
    assert f"replay matches {task}" in capsys.readouterr().out

    assert cli.main(["task", "replay", task, HELLO, "--backend", "fake"]) == 1
    assert f"replay differs from {task}" in capsys.readouterr().out


def test_task_cancel(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    argv = ["task", "submit", HELLO, "--text", "x", "--backend", "fake"]
    assert cli.main([*argv, "--fake", "triage=needs_info"]) == 0
    [task] = _task_ids(capsys.readouterr().out)
    assert cli.main(["task", "cancel", task]) == 0
    assert cli.main(["task", "cancel", task]) == 1
    assert "already cancelled" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "code", "message"),
    [
        (
            ["task", "submit", HELLO, "--text", "x", "--backend", "fake", "--fake", "x=y"],
            2,
            "not a stage",
        ),
        (
            ["task", "submit", HELLO, "--text", "x", "--backend", "fake", "--fake", "triage"],
            2,
            "expected STAGE=",
        ),
        (
            ["task", "submit", HELLO, "--text", "x", "--backend", "fake", "--fake-cost", "-1"],
            2,
            "negative",
        ),
        (
            ["task", "submit", "/nonexistent", "--text", "x", "--backend", "fake"],
            2,
            "invalid factory",
        ),
        (["task", "submit", HELLO, "--file", "/nonexistent", "--backend", "fake"], 2, "--file"),
        (["task", "submit", HELLO, "--text", " ", "--backend", "fake"], 1, "empty"),
        (["task", "show", "task-0000000000000000"], 2, "does not exist"),
        (
            ["task", "replay", "task-0000000000000000", HELLO, "--backend", "fake"],
            2,
            "does not exist",
        ),
        (["task", "run", "task-0000000000000000", HELLO, "--backend", "fake"], 1, "does not exist"),
    ],
)
def test_task_errors(
    capsys: pytest.CaptureFixture[str], data_dir: Path, argv: list[str], code: int, message: str
) -> None:
    assert cli.main(argv) == code
    assert message in capsys.readouterr().err


def test_task_backend_is_required(data_dir: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["task", "submit", HELLO, "--text", "x"])


def test_replay_of_an_active_task_is_refused(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    assert cli.main(["task", "submit", HELLO, "--text", "x", "--no-run", "--backend", "fake"]) == 0
    [task] = _task_ids(capsys.readouterr().out)
    assert cli.main(["task", "replay", task, HELLO, "--backend", "fake"]) == 2
    assert "still active" in capsys.readouterr().err


def test_task_in_process_sandboxes(
    capsys: pytest.CaptureFixture[str], data_dir: Path, local_hello: Path
) -> None:
    argv = ["task", "submit", str(local_hello), "--text", "x", "--label", "trivial"]
    argv += ["--backend", "sandbox-fake", "--runner", "process", "--fake", "implement=FAIL"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "done  stage deliver" in out
    assert "run       implement failed" in out
    [task] = _task_ids(out)
    replay = ["task", "replay", task, str(local_hello), "--backend", "sandbox-fake"]
    assert cli.main([*replay, "--runner", "process", "--fake", "implement=FAIL"]) == 0
    assert f"replay matches {task}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--runner", "docker"], "--image is required"),
        (["--runner", "process", "--fake-cost", "1"], "in-process fake backend only"),
    ],
)
def test_sandbox_backend_usage_errors(
    capsys: pytest.CaptureFixture[str], data_dir: Path, extra: list[str], message: str
) -> None:
    argv = ["task", "submit", HELLO, "--text", "x", "--backend", "sandbox-fake", *extra]
    assert cli.main(argv) == 2
    assert message in capsys.readouterr().err


def test_docker_runner_that_is_not_available(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    argv = ["task", "submit", HELLO, "--text", "x", "--backend", "sandbox-fake"]
    assert cli.main([*argv, "--image", "img:1"]) == 2
    assert "runner docker:" in capsys.readouterr().err


def test_unreachable_repository_is_an_intake_error(
    capsys: pytest.CaptureFixture[str], data_dir: Path, local_hello: Path, git_repo: Path
) -> None:
    import shutil

    shutil.rmtree(git_repo)
    argv = ["task", "submit", str(local_hello), "--text", "x"]
    assert cli.main([*argv, "--backend", "sandbox-fake", "--runner", "process"]) == 1
    assert "repository aspire-code-factory:" in capsys.readouterr().err


def test_sandbox_fake_command_needs_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACF_SANDBOX_INPUTS", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        cli.main(["sandbox", "fake"])
