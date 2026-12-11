"""The `notifications` table (spec 7.2, 8.13). Only the Notification module writes it.

One row per channel: an event that also goes out by email or SMS gets an `IN_APP` row and an
`EMAIL` (or `SMS`) row. In-app rows are delivered by being stored (status `SENT` at once, then
`READ`); the others are `QUEUED` until the worker sends them (`SENT`) or gives up after five
attempts (`FAILED`). `dedupe_key` makes a replayed event a no-op (NOTIF-R1). Payloads hold ids,
times, amounts and titles, never tokens, codes or contact details: the address is looked up
when the message is sent.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

CHANNELS = ("IN_APP", "EMAIL", "SMS", "PUSH")
STATUSES = ("QUEUED", "SENT", "FAILED", "READ")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(_in("channel", CHANNELS), name="channel"),
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
        # A user's in-app list, newest first, and the unread count.
        Index(
            "notifications_inbox_idx",
            "user_id",
            text("created_at DESC"),
            postgresql_where=text("channel = 'IN_APP'"),
        ),
        Index(
            "notifications_unread_idx",
            "user_id",
            postgresql_where=text("channel = 'IN_APP' AND read_at IS NULL"),
        ),
        # The worker's queue.
        Index(
            "notifications_due_idx",
            "next_attempt_at",
            postgresql_where=text("status = 'QUEUED'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    channel: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default="QUEUED", default="QUEUED")
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text)  # an error code, never message text
    dedupe_key: Mapped[str | None] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
