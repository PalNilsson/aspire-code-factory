"""Intake: turn a request into a task.

The request text and the labels as given are untrusted, so they go into the
intake record (the task's snapshot artifact), never into an event. The
``task.created`` event carries the normalised labels and the snapshot's
digest. A replay creates a new task from the same snapshot (docs/stages.md).
"""

import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from aspire_cf.config import Factory
from aspire_cf.store import ArtifactCreated, Store, TaskCreated, new_task_id

INTAKE_FORMAT: Literal["acf.intake/v0"] = "acf.intake/v0"
SNAPSHOT_NAME = "intake.json"
MAX_LABELS = 32
MAX_REQUEST_BYTES = 1 << 20

_LABEL = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,62}$")
_SOURCE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_NOT_LABEL = re.compile(r"[^a-z0-9._:/-]+")


class IntakeError(ValueError):
    """A request cannot become a task."""


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
    )


class PinnedRepository(_Model):
    id: str
    url: str
    #: The commit HEAD pointed to at intake; None if the task was submitted unpinned.
    sha: str | None = None


class IntakeRecord(_Model):
    """The snapshot artifact of a task (``intake.json``)."""

    format: Literal["acf.intake/v0"] = INTAKE_FORMAT
    factory: str
    fingerprint: str  # of the factory files when the task was submitted
    source: str
    labels: list[str]  # normalised, as in task.created
    given_labels: list[str]  # as the trigger gave them; untrusted
    request: str  # untrusted
    repositories: list[PinnedRepository] = Field(default_factory=list[PinnedRepository])

    def to_bytes(self) -> bytes:
        data = self.model_dump(by_alias=True)
        return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def normalise_label(raw: str) -> str | None:
    """A lower-case token (letters, digits, ``. _ : / -``), or None if nothing is left.

    Accents are removed, other characters and spaces become ``-``, and the
    result is cut to 63 characters: ``"Good First Issue"`` → ``good-first-issue``.
    """
    text = unicodedata.normalize("NFKD", raw)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = _NOT_LABEL.sub("-", text.strip())
    text = re.sub(r"-{2,}", "-", text)
    text = re.sub(r"^[^a-z0-9]+", "", text)[:63].rstrip("-")
    return text if _LABEL.match(text) else None


def normalise_labels(raw: Iterable[str]) -> list[str]:
    """Normalised labels in the order given, without duplicates or empty ones."""
    labels: list[str] = []
    for item in raw:
        label = normalise_label(item)
        if label is not None and label not in labels:
            labels.append(label)
    return labels


def _check_request(text: str) -> str:
    if not text.strip():
        raise IntakeError("the request is empty")
    if len(text.encode()) > MAX_REQUEST_BYTES:
        raise IntakeError(f"the request is larger than {MAX_REQUEST_BYTES} bytes")
    return text


def submit(
    store: Store,
    factory: Factory,
    request: str,
    *,
    source: str = "cli",
    labels: Sequence[str] = (),
    actor: str = "cli",
    pin: Callable[[str], str] | None = None,
) -> str:
    """Record a new task with its intake record; returns the task id.

    ``pin`` maps a repository URL to the commit its HEAD points to
    (:func:`aspire_cf.repos.resolve_head`). Without it, no commits are
    recorded, which is enough for backends that need no workspace.
    """
    if not _SOURCE.match(source):
        raise IntakeError(f"source {source[:64]!r} is not a lower-case name")
    normalised = normalise_labels(labels)
    if len(normalised) > MAX_LABELS:
        raise IntakeError(f"{len(normalised)} labels; at most {MAX_LABELS} are allowed")
    repositories: list[PinnedRepository] = []
    for repo in factory.config.repositories:
        try:
            sha = None if pin is None else pin(repo.url)
        except Exception as exc:  # e.g. RepoError: the repository cannot be reached
            raise IntakeError(f"repository {repo.id}: {exc}") from None
        repositories.append(PinnedRepository(id=repo.id, url=repo.url, sha=sha))
    record = IntakeRecord(
        factory=factory.config.id,
        fingerprint=factory.fingerprint,
        source=source,
        labels=normalised,
        given_labels=list(labels),
        request=_check_request(request),
        repositories=repositories,
    )
    return _create(store, actor, record.to_bytes(), record, replay_of=None)


def read_intake(store: Store, snapshot: str) -> IntakeRecord:
    try:
        return IntakeRecord.model_validate_json(store.artifacts.read(snapshot))
    except ValidationError as exc:
        raise IntakeError(f"snapshot {snapshot} is not an intake record: {exc}") from None


def created_event(store: Store, task: str) -> TaskCreated:
    """The ``task.created`` payload of a task."""
    first = store.events(task=task, limit=1)
    if not first or not isinstance(first[0].payload, TaskCreated):
        raise IntakeError(f"task {task} does not exist")
    return first[0].payload


def replay(store: Store, factory: Factory, task: str, *, actor: str = "cli") -> str:
    """Create a new task from ``task``'s snapshot; returns the new task id.

    The factory must be the same one (by id); its files may have changed,
    which :func:`config_changed` reports.
    """
    created = created_event(store, task)
    if created.factory != factory.config.id:
        raise IntakeError(
            f"task {task} belongs to factory {created.factory!r}, not {factory.config.id!r}"
        )
    record = read_intake(store, created.snapshot)
    data = store.artifacts.read(created.snapshot)
    return _create(store, actor, data, record, replay_of=task)


def config_changed(store: Store, factory: Factory, task: str) -> bool:
    """Whether the factory files differ from those the task was submitted with."""
    record = read_intake(store, created_event(store, task).snapshot)
    return record.fingerprint != factory.fingerprint


def _create(
    store: Store, actor: str, data: bytes, record: IntakeRecord, *, replay_of: str | None
) -> str:
    task = new_task_id()
    snapshot = store.artifacts.put(data)
    store.append_all(
        task,
        actor,
        [
            TaskCreated(
                factory=record.factory,
                source=record.source,
                labels=record.labels,
                snapshot=snapshot,
                replay_of=replay_of,
            ),
            ArtifactCreated(
                digest=snapshot,
                kind="snapshot",
                name=SNAPSHOT_NAME,
                media_type="application/json",
                size=len(data),
            ),
        ],
    )
    return task
