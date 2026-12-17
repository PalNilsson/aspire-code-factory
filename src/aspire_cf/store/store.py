"""The task store: an append-only event log with projections, on SQLite.

Appending validates the payload, checks that every referenced artifact
exists, writes the event and updates the projections in one transaction.
Writers take SQLite's write lock at the start of the transaction (``BEGIN
IMMEDIATE``), so concurrent appends queue instead of failing half-way.

Layout of the data directory::

    <data>/factory.db        events, meta, projections (WAL mode)
    <data>/artifacts/        content-addressed files (see artifacts.py)
"""

import hashlib
import sqlite3
import uuid
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ValidationError
from sqlalchemy import (
    Connection,
    Engine,
    create_engine,
    event,
    func,
    insert,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import Session

from aspire_cf.store import projections
from aspire_cf.store.artifacts import ArtifactStore
from aspire_cf.store.events import (
    PAYLOAD_TYPES,
    Actor,
    ArtifactCreated,
    ArtifactKind,
    Event,
    FileName,
    MediaType,
    Payload,
    TaskId,
)
from aspire_cf.store.tables import (
    APPEND_ONLY_TRIGGERS,
    PROJECTIONS,
    SCHEMA_VERSION,
    Base,
    DeliverableRow,
    EventRow,
    GateRow,
    Meta,
    PlaceholderRow,
    RunRow,
    TaskArtifactRow,
    TaskRow,
)

DB_FILE = "factory.db"
ARTIFACTS_DIR = "artifacts"
_WRITE = "acf_write"


class _Envelope(BaseModel):
    task: TaskId
    actor: Actor


class _ArtifactMeta(BaseModel):
    name: FileName
    media_type: MediaType


class StoreError(RuntimeError):
    """The store cannot be opened, or an append was refused."""


def utc_now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- read views


@dataclass(frozen=True, slots=True)
class TaskView:
    id: str
    factory: str
    source: str
    labels: tuple[str, ...]
    snapshot: str
    state: str
    stage: str | None
    cost_usd: float
    created_at: datetime
    updated_at: datetime
    last_seq: int


@dataclass(frozen=True, slots=True)
class RunView:
    id: str
    task: str
    stage: str
    worker: str
    model: str
    status: str
    outcome: str | None
    result: str | None
    cost_usd: float
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class GateView:
    id: str
    task: str
    stage: str
    kind: str
    subject: str | None
    status: str
    decision: str | None
    human: str | None
    note: str | None
    opened_at: datetime
    decided_at: datetime | None


@dataclass(frozen=True, slots=True)
class ArtifactView:
    seq: int
    task: str
    digest: str
    kind: str
    name: str
    media_type: str
    size: int
    run: str | None


@dataclass(frozen=True, slots=True)
class DeliverableView:
    seq: int
    task: str
    kind: str
    artifact: str | None
    url: str | None
    created_at: datetime


def _view[V](cls: type[V], row: Base) -> V:
    names = [f.name for f in fields(cls)]  # type: ignore[arg-type]
    values: dict[str, Any] = {name: getattr(row, name) for name in names}
    if "labels" in values:
        values["labels"] = tuple(values["labels"])
    return cls(**values)


# --------------------------------------------------------------------- store


def _make_engine(path: Path) -> Engine:
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    def _on_connect(dbapi_connection: sqlite3.Connection, _: object) -> None:
        # Let SQLAlchemy's "begin" event issue BEGIN, so writers can ask for IMMEDIATE.
        dbapi_connection.isolation_level = None
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON"):
            dbapi_connection.execute(f"PRAGMA {pragma}")

    def _on_begin(connection: Connection) -> None:
        write = connection.get_execution_options().get(_WRITE, False)
        connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

    event.listen(engine, "connect", _on_connect)
    event.listen(engine, "begin", _on_begin)
    return engine


class Store:
    """Open with :meth:`open`; close with :meth:`close` (or use it as a context manager)."""

    def __init__(
        self, engine: Engine, artifacts: ArtifactStore, clock: Callable[[], datetime]
    ) -> None:
        self._engine = engine
        self._writer = engine.execution_options(**{_WRITE: True})
        self.artifacts = artifacts
        self._clock = clock

    @classmethod
    def open(cls, data_dir: Path, *, clock: Callable[[], datetime] = utc_now) -> Self:
        """Open or create the store in ``data_dir``, or raise :class:`StoreError`."""
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            artifacts = ArtifactStore(data_dir / ARTIFACTS_DIR)
        except OSError as exc:
            raise StoreError(f"data directory {data_dir} is not usable: {exc}") from None
        engine = _make_engine(data_dir / DB_FILE)
        try:
            with engine.execution_options(**{_WRITE: True}).begin() as conn:
                _initialise(conn)
        except StoreError:
            engine.dispose()
            raise
        except Exception as exc:
            engine.dispose()
            raise StoreError(f"cannot open the database in {data_dir}: {exc}") from None
        return cls(engine, artifacts, clock)

    def close(self) -> None:
        self._engine.dispose()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def now(self) -> datetime:
        """The store's clock, which also dates every event."""
        return self._clock()

    def ping(self) -> bool:
        """Readiness: the database answers and has the expected schema."""
        try:
            with self._engine.connect() as conn:
                value = conn.scalar(select(Meta.value).where(Meta.key == "schema_version"))
            return value == str(SCHEMA_VERSION)
        except Exception:
            return False

    # ------------------------------------------------------------- writing

    @contextmanager
    def _write(self) -> Generator[Session]:
        with Session(self._writer, expire_on_commit=False) as session, session.begin():
            yield session

    def append(self, task: str, actor: str, payload: Payload) -> Event:
        """Append one event; see :meth:`append_all`."""
        return self.append_all(task, actor, [payload])[0]

    def append_all(self, task: str, actor: str, payloads: Sequence[Payload]) -> list[Event]:
        """Append events for one task atomically: all of them or none.

        Raises :class:`StoreError` for an invalid payload, an unknown artifact
        or an event that does not fit the log
        (:class:`~aspire_cf.store.projections.ProjectionError`).
        """
        checked = [self._check(task, actor, p) for p in payloads]
        if not checked:
            raise StoreError("nothing to append")
        appended: list[Event] = []
        try:
            with self._write() as session:
                for payload in checked:
                    appended.append(self._insert(session, task, actor, payload))
        except projections.ProjectionError as exc:
            raise StoreError(str(exc)) from None
        return appended

    def _check(self, task: str, actor: str, payload: Payload) -> Payload:
        try:
            _Envelope(task=task, actor=actor)
            if PAYLOAD_TYPES.get(payload.type) is not type(payload):
                raise StoreError(f"unregistered payload type {type(payload).__name__}")
            # Validate again: model_construct() skips validation.
            payload = type(payload).model_validate(payload.model_dump())
        except ValidationError as exc:
            raise StoreError(f"invalid event: {exc}") from None
        missing = [d for d in payload.digests() if not self.artifacts.exists(d)]
        if missing:
            raise StoreError(f"{payload.type}: unknown artifact(s) {', '.join(missing)}")
        return payload

    def _insert(self, session: Session, task: str, actor: str, payload: Payload) -> Event:
        row = EventRow(
            id=uuid.uuid4().hex,
            type=payload.type,
            task=task,
            actor=actor,
            at=self._clock(),
            payload=payload.model_dump_json(),
        )
        session.add(row)
        session.flush()
        stored = Event(row.seq, row.id, task, actor, row.at, payload)
        projections.apply(session, stored)
        return stored

    def add_artifact(
        self,
        task: str,
        actor: str,
        data: bytes,
        *,
        kind: ArtifactKind,
        name: str,
        media_type: str,
        run: str | None = None,
    ) -> str:
        """Store content and record it for a task; returns the digest."""
        try:
            _ArtifactMeta(name=name, media_type=media_type)
        except ValidationError as exc:
            raise StoreError(f"invalid artifact metadata: {exc}") from None
        digest = self.artifacts.put(data)
        self.append(
            task,
            actor,
            ArtifactCreated(
                digest=digest, kind=kind, name=name, media_type=media_type, size=len(data), run=run
            ),
        )
        return digest

    def placeholders(
        self, task: str, items: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], str]:
        """``<LABEL_n>`` for each (label, original value), numbered per task and label.

        The same value always gets the same placeholder within a task, so
        sandbox inputs and model calls agree. Only a digest of the value is
        stored.
        """
        result: dict[tuple[str, str], str] = {}
        with self._write() as session:
            for label, value in items:
                if (label, value) in result:
                    continue
                digest = hashlib.sha256(value.encode()).hexdigest()
                row = session.get(PlaceholderRow, (task, label, digest))
                if row is None:
                    last = session.scalar(
                        select(func.max(PlaceholderRow.number)).where(
                            PlaceholderRow.task == task, PlaceholderRow.label == label
                        )
                    )
                    row = PlaceholderRow(
                        task=task, label=label, digest=digest, number=(last or 0) + 1
                    )
                    session.add(row)
                    session.flush()
                result[(label, value)] = f"<{label}_{row.number}>"
        return result

    def rebuild_projections(self) -> int:
        """Drop the projections and replay the whole log; returns the number of events."""
        count = 0
        with self._write() as session:
            conn = session.connection()
            tables = [Base.metadata.tables[t.__tablename__] for t in PROJECTIONS]
            Base.metadata.drop_all(conn, tables=tables)
            Base.metadata.create_all(conn)
            for stored in self._iter_events(session, task=None, after=0, limit=None):
                projections.apply(session, stored)
                count += 1
        return count

    # ------------------------------------------------------------- reading

    @contextmanager
    def _read(self) -> Generator[Session]:
        with Session(self._engine) as session, session.begin():
            yield session

    def events(self, *, task: str | None = None, after: int = 0, limit: int = 1000) -> list[Event]:
        """Events in log order, optionally for one task, starting after ``seq``."""
        with self._read() as session:
            return list(self._iter_events(session, task=task, after=after, limit=limit))

    @staticmethod
    def _iter_events(
        session: Session, *, task: str | None, after: int, limit: int | None
    ) -> Iterator[Event]:
        query = select(EventRow).where(EventRow.seq > after).order_by(EventRow.seq)
        if task is not None:
            query = query.where(EventRow.task == task)
        if limit is not None:
            query = query.limit(limit)
        for row in session.scalars(query):
            payload_type = PAYLOAD_TYPES.get(row.type)
            if payload_type is None:
                raise StoreError(f"event {row.seq} has unknown type {row.type!r}")
            payload = payload_type.model_validate_json(row.payload)
            yield Event(row.seq, row.id, row.task, row.actor, row.at, payload)

    def task(self, task_id: str) -> TaskView | None:
        with self._read() as session:
            row = session.get(TaskRow, task_id)
            return None if row is None else _view(TaskView, row)

    def tasks(self, *, state: str | None = None) -> list[TaskView]:
        query = select(TaskRow).order_by(TaskRow.created_at)
        if state is not None:
            query = query.where(TaskRow.state == state)
        with self._read() as session:
            return [_view(TaskView, row) for row in session.scalars(query)]

    def runs(self, task_id: str) -> list[RunView]:
        query = select(RunRow).where(RunRow.task == task_id).order_by(RunRow.started_at)
        with self._read() as session:
            return [_view(RunView, row) for row in session.scalars(query)]

    def runs_in_stage(self, task_id: str, stage: str) -> int:
        with self._read() as session:
            return projections.runs_in_stage(session, task_id, stage)

    def gates(self, *, task: str | None = None, status: str | None = None) -> list[GateView]:
        query = select(GateRow).order_by(GateRow.opened_at)
        if task is not None:
            query = query.where(GateRow.task == task)
        if status is not None:
            query = query.where(GateRow.status == status)
        with self._read() as session:
            return [_view(GateView, row) for row in session.scalars(query)]

    def task_artifacts(self, task_id: str) -> list[ArtifactView]:
        query = select(TaskArtifactRow).where(TaskArtifactRow.task == task_id)
        with self._read() as session:
            return [_view(ArtifactView, r) for r in session.scalars(query.order_by("seq"))]

    def deliverables(self, task_id: str) -> list[DeliverableView]:
        query = select(DeliverableRow).where(DeliverableRow.task == task_id)
        with self._read() as session:
            return [_view(DeliverableView, r) for r in session.scalars(query.order_by("seq"))]


def _initialise(conn: Connection) -> None:
    existing = set(inspect(conn).get_table_names())
    if not existing:
        Base.metadata.create_all(conn)
        for ddl in APPEND_ONLY_TRIGGERS:
            conn.exec_driver_sql(ddl)
        conn.execute(insert(Meta).values(key="schema_version", value=str(SCHEMA_VERSION)))
        return
    if "meta" not in existing or "events" not in existing:
        raise StoreError("the database exists but is not an ASPIRE store")
    version = conn.scalar(select(Meta.value).where(Meta.key == "schema_version"))
    if version != str(SCHEMA_VERSION):
        raise StoreError(
            f"database schema version {version}, but this release needs {SCHEMA_VERSION}; "
            "there are no migrations yet"
        )
    triggers = set(
        conn.scalars(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).all()
    )
    if not {"events_no_update", "events_no_delete"} <= triggers:
        raise StoreError("the events table has lost its append-only triggers")
    Base.metadata.create_all(conn)  # projection tables added since the database was created
