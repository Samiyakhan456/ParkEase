"""The `disputes` table (spec 7.2, 8.15). Only the Dispute module writes it.

As in the spec, plus who the dispute is between (`driver_id`, `host_user_id`, copied from the
booking when it is opened, so each side can list its disputes), which side opened it, the
refund an admin granted, and `updated_at`. A booking has at most one dispute that is still
`OPEN` or `UNDER_REVIEW` (a partial unique index); a new one may follow once it is settled.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

STATUSES = ("OPEN", "UNDER_REVIEW", "RESOLVED", "REJECTED")
ACTIVE = ("OPEN", "UNDER_REVIEW")
SIDES = ("DRIVER", "HOST")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


# The partial unique index's condition, as literal SQL. Upserts name the same text as their
# ON CONFLICT condition: with the values sent as parameters PostgreSQL cannot match the index
# once it plans the prepared statement generically (DECISIONS D78).
ACTIVE_CONDITION = _in("status", ACTIVE)


class Dispute(Base):
    __tablename__ = "disputes"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint(_in("opened_as", SIDES), name="opened_as"),
        CheckConstraint("refund_paise >= 0", name="refund_paise"),
        Index(
            "disputes_one_active_per_booking",
            "booking_id",
            unique=True,
            postgresql_where=text(ACTIVE_CONDITION),
        ),
        Index("disputes_queue_idx", "status", "created_at"),
        Index("disputes_driver_idx", "driver_id", text("created_at DESC")),
        Index("disputes_host_idx", "host_user_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"))
    opened_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    opened_as: Mapped[str] = mapped_column(Text)
    driver_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    host_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="OPEN", default="OPEN")
    resolution: Mapped[str | None] = mapped_column(Text)
    refund_paise: Mapped[int] = mapped_column(server_default="0", default=0)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
