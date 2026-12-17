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
