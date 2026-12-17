import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aspire_cf import intake
from aspire_cf.config import Factory, load_factory
from aspire_cf.store import Store, StoreError, TaskCreated, new_task_id

ROOT = Path(__file__).resolve().parents[1]
HELLO = ROOT / "examples" / "hello"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store.open(tmp_path / "data") as s:
        yield s


@pytest.fixture
def hello() -> Factory:
    return load_factory(HELLO)


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ("trivial", "trivial"),
        ("Trivial", "trivial"),
        ("  Good First Issue ", "good-first-issue"),
        ("área/Bug", "area/bug"),
        ("kind:bug", "kind:bug"),
        ("v1.2_rc", "v1.2_rc"),
        ("--x--", "x"),
        ("._x", "x"),
        ("C++", "c"),
        ("Straße", "strasse"),
        ("a" * 80, "a" * 63),
        ("a" * 62 + " b", "a" * 62),
        ("!!!", None),
        ("", None),
        ("日本", None),
    ],
)
def test_normalise_label(raw: str, label: str | None) -> None:
    assert intake.normalise_label(raw) == label


def test_normalise_labels_keeps_order_and_drops_duplicates() -> None:
    assert intake.normalise_labels(["B", "a", "b", "", "A ", "c"]) == ["b", "a", "c"]


def test_submit_records_task_and_snapshot(store: Store, hello: Factory) -> None:
    task = intake.submit(
        store, hello, "Fix the README.\n", source="github", labels=["Trivial", "trivial", "?"]
    )
    [created, artifact] = store.events(task=task)
    assert created.actor == "cli"
    assert created.payload == TaskCreated(
        factory="hello",
        source="github",
        labels=["trivial"],
        snapshot=created.payload.snapshot,  # type: ignore[attr-defined]
    )
    assert artifact.type == "artifact.created"
    [snapshot] = store.task_artifacts(task)
    assert (snapshot.kind, snapshot.name, snapshot.media_type) == (
        "snapshot",
        "intake.json",
        "application/json",
    )
    record = json.loads(store.artifacts.read(snapshot.digest))
    assert record == {
        "factory": "hello",
        "fingerprint": hello.fingerprint,
        "format": "acf.intake/v0",
        "givenLabels": ["Trivial", "trivial", "?"],
        "labels": ["trivial"],
        "repositories": [
            {
                "id": "aspire-code-factory",
                "url": "https://github.com/PalNilsson/aspire-code-factory",
                "sha": None,
            }
        ],
        "request": "Fix the README.\n",
        "source": "github",
    }
    assert intake.read_intake(store, snapshot.digest).request == "Fix the README.\n"


@pytest.mark.parametrize(
    ("request_text", "kwargs", "message"),
    [
        ("", {}, "empty"),
        (" \n\t", {}, "empty"),
        ("x" * (intake.MAX_REQUEST_BYTES + 1), {}, "larger than"),
        ("x", {"source": "GitHub"}, "not a lower-case name"),
        ("x", {"labels": [f"l{i}" for i in range(33)]}, "33 labels"),
    ],
)
def test_submit_refuses(
    store: Store, hello: Factory, request_text: str, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(intake.IntakeError, match=message):
        intake.submit(store, hello, request_text, **kwargs)  # type: ignore[arg-type]
    assert store.tasks() == []


def test_identical_requests_share_a_snapshot(store: Store, hello: Factory) -> None:
    first = intake.submit(store, hello, "same")
    second = intake.submit(store, hello, "same")
    assert first != second
    assert store.task(first).snapshot == store.task(second).snapshot  # type: ignore[union-attr]


def test_fingerprint_follows_the_factory_files(tmp_path: Path, hello: Factory) -> None:
    copy = tmp_path / "hello"
    shutil.copytree(HELLO, copy)
    assert load_factory(copy).fingerprint == hello.fingerprint
    (copy / "stages" / "deliver.md").write_text("Another prompt.\n", encoding="utf-8")
    changed = load_factory(copy).fingerprint
    assert changed != hello.fingerprint
    (copy / "README").write_text("not used by the factory\n", encoding="utf-8")
    assert load_factory(copy).fingerprint == changed


def test_replay_reuses_the_snapshot(store: Store, hello: Factory, tmp_path: Path) -> None:
    original = intake.submit(store, hello, "Fix it.", labels=["Trivial"])
    copy = intake.replay(store, hello, original, actor="human:paul")
    [created, _] = store.events(task=copy)
    assert created.actor == "human:paul"
    assert isinstance(created.payload, TaskCreated)
    assert created.payload.replay_of == original
    assert created.payload.labels == ["trivial"]
    assert created.payload.snapshot == store.task(original).snapshot  # type: ignore[union-attr]
    assert not intake.config_changed(store, hello, original)

    changed_dir = tmp_path / "hello"
    shutil.copytree(HELLO, changed_dir)
    (changed_dir / "stages" / "triage.md").write_text("Changed.\n", encoding="utf-8")
    assert intake.config_changed(store, load_factory(changed_dir), original)


def test_replay_refusals(
    store: Store,
    hello: Factory,
    write_factory: Callable[[dict[str, Any]], Path],
    loop_config: dict[str, Any],
) -> None:
    with pytest.raises(intake.IntakeError, match="does not exist"):
        intake.replay(store, hello, new_task_id())
    task = intake.submit(store, hello, "x")
    other = load_factory(write_factory(loop_config))
    with pytest.raises(intake.IntakeError, match="belongs to factory 'hello', not 'loop'"):
        intake.replay(store, other, task)


def test_store_refuses_replay_of_an_unknown_task(store: Store) -> None:
    snapshot = store.artifacts.put(b"{}")
    payload = TaskCreated(
        factory="hello", source="cli", snapshot=snapshot, replay_of="task-0000000000000000"
    )
    with pytest.raises(StoreError, match="replayed task task-0000000000000000 does not exist"):
        store.append(new_task_id(), "cli", payload)


def test_snapshot_that_is_not_an_intake_record(store: Store) -> None:
    digest = store.artifacts.put(b'{"request": "x"}')
    with pytest.raises(intake.IntakeError, match="not an intake record"):
        intake.read_intake(store, digest)


def test_submit_pins_repository_commits(store: Store, hello: Factory) -> None:
    urls: list[str] = []

    def pin(url: str) -> str:
        urls.append(url)
        return "a" * 40

    task = intake.submit(store, hello, "x", pin=pin)
    record = intake.read_intake(store, store.task(task).snapshot)  # type: ignore[union-attr]
    assert [(r.id, r.sha) for r in record.repositories] == [("aspire-code-factory", "a" * 40)]
    assert urls == ["https://github.com/PalNilsson/aspire-code-factory"]


def test_pinning_failure_is_an_intake_error(store: Store, hello: Factory) -> None:
    def pin(url: str) -> str:
        raise RuntimeError("unreachable")

    with pytest.raises(intake.IntakeError, match="repository aspire-code-factory: unreachable"):
        intake.submit(store, hello, "x", pin=pin)
    assert store.tasks() == []
