"""The `risk_flags` and `risk_signals` tables (spec 7.2, 8.14). Only the Risk module writes
them.

`risk_flags` as in the spec, plus `hits` (how many events matched while the flag was open),
`updated_at` and `reviewed_at`. One OPEN flag per rule and subject (RISK-R2): a partial unique
index; a later match adds a hit to it.

`risk_signals` is the module's own short memory of the events it saw (one row per event and
subject), so each rule counts within its window without reading other modules' tables. Rows
older than two days are deleted by the worker (DECISIONS D71).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

FLAG_STATUSES = ("OPEN", "REVIEWED", "DISMISSED", "ACTIONED")
SUBJECT_TYPES = ("user", "host", "booking", "scanner")
SOURCES = ("RULE", "ML")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


# The partial unique index's condition, as literal SQL. Upserts name the same text as their
# ON CONFLICT condition: with the values sent as parameters PostgreSQL cannot match the index
# once it plans the prepared statement generically (DECISIONS D78).
OPEN_CONDITION = "status = 'OPEN'"


class RiskFlag(Base):
    __tablename__ = "risk_flags"
    __table_args__ = (
        CheckConstraint(_in("status", FLAG_STATUSES), name="status"),
        CheckConstraint(_in("subject_type", SUBJECT_TYPES), name="subject_type"),
        CheckConstraint(_in("source", SOURCES), name="source"),
        CheckConstraint("score BETWEEN 0 AND 100", name="score"),
        Index(
            "risk_flags_one_open_per_rule_subject",
            "rule_code",
            "subject_type",
            "subject_id",
            unique=True,
            postgresql_where=text(OPEN_CONDITION),
        ),
        Index("risk_flags_queue_idx", "status", text("score DESC"), "created_at"),
        Index("risk_flags_subject_idx", "subject_type", "subject_id", "rule_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    subject_type: Mapped[str] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID]
    rule_code: Mapped[str] = mapped_column(Text)
    score: Mapped[int] = mapped_column(server_default="0", default=0)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default="OPEN", default="OPEN")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    review_note: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, server_default="RULE", default="RULE")
    hits: Mapped[int] = mapped_column(server_default="1", default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RiskSignal(Base):
    __tablename__ = "risk_signals"
    __table_args__ = (
        UniqueConstraint("event_id", "signal", "subject_type", "subject_id"),
        Index("risk_signals_lookup_idx", "signal", "subject_type", "subject_id", "occurred_at"),
        Index("risk_signals_occurred_idx", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[int] = mapped_column(BigInteger)
    signal: Mapped[str] = mapped_column(Text)
    subject_type: Mapped[str] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
