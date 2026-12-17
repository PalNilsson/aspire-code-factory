"""Database tables: the event log, metadata and the projections.

``events`` is the source of truth and is append-only (database triggers
refuse UPDATE and DELETE). The other tables except ``meta`` are projections:
they can be dropped and rebuilt from the log at any time.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

#: Bumped when a change to the log or meta tables needs a migration. Changes
#: to projection tables only need a rebuild (``acf store rebuild``).
SCHEMA_VERSION = 1


class UTCDateTime(TypeDecorator[datetime]):
    """Aware UTC datetimes stored as ISO 8601 text, so the time zone survives SQLite."""

    impl = String(32)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use an aware UTC datetime")
        return value.astimezone(UTC).isoformat(timespec="microseconds")

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return datetime.fromisoformat(str(value))


class Base(DeclarativeBase):
    pass


class Meta(Base):
    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class EventRow(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_task_seq", "task", "seq"), {"sqlite_autoincrement": True})

    seq: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(32), unique=True)
    type: Mapped[str] = mapped_column(String(64))
    task: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(160))
    at: Mapped[datetime] = mapped_column(UTCDateTime())
    payload: Mapped[str] = mapped_column(Text)


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    factory: Mapped[str] = mapped_column(String(63))
    source: Mapped[str] = mapped_column(String(63))
    labels: Mapped[list[str]] = mapped_column(JSON)
    snapshot: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), index=True)
    stage: Mapped[str | None] = mapped_column(String(63))
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_seq: Mapped[int]


class RunRow(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_task_stage", "task", "stage"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task: Mapped[str] = mapped_column(ForeignKey("tasks.id"))
    stage: Mapped[str] = mapped_column(String(63))
    worker: Mapped[str] = mapped_column(String(63))
    model: Mapped[str] = mapped_column(String(63))
    status: Mapped[str] = mapped_column(String(16))  # running, or a RunStatus
    outcome: Mapped[str | None] = mapped_column(String(63))
    result: Mapped[str | None] = mapped_column(String(64))
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class GateRow(Base):
    __tablename__ = "gates"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    stage: Mapped[str] = mapped_column(String(63))
    kind: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), index=True)  # open, decided
    decision: Mapped[str | None] = mapped_column(String(63))
    human: Mapped[str | None] = mapped_column(String(128))
    note: Mapped[str | None] = mapped_column(String(64))
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime())
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class TaskArtifactRow(Base):
    __tablename__ = "task_artifacts"

    seq: Mapped[int] = mapped_column(primary_key=True)  # the artifact.created event
    task: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    digest: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(128))
    media_type: Mapped[str] = mapped_column(String(96))
    size: Mapped[int]
    run: Mapped[str | None] = mapped_column(ForeignKey("runs.id"))


class DeliverableRow(Base):
    __tablename__ = "deliverables"

    seq: Mapped[int] = mapped_column(primary_key=True)  # the deliverable.created event
    task: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    artifact: Mapped[str | None] = mapped_column(String(64))
    url: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())


class PlaceholderRow(Base):
    """Redaction placeholders per task (docs/data-protection.md).

    Not a projection: it is not derived from events (which never hold the
    originals), so a rebuild keeps it. ``digest`` is the SHA-256 of the
    original value; the originals themselves stay in the artifact store.
    """

    __tablename__ = "placeholders"

    task: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(32), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    number: Mapped[int]


#: Projection tables, children first (the order to empty them in).
PROJECTIONS = (DeliverableRow, TaskArtifactRow, GateRow, RunRow, TaskRow)

APPEND_ONLY_TRIGGERS = (
    "CREATE TRIGGER events_no_update BEFORE UPDATE ON events "
    "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END",
    "CREATE TRIGGER events_no_delete BEFORE DELETE ON events "
    "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END",
)
