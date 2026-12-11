"""The `payouts` and `payout_items` tables (spec 7.2, 8.12). Only the Earnings module writes
them; the money itself moves in the Payment module's ledger.

As in the spec, plus: `attempts`, `lease_until` (a payout sent by a worker that died is sent
again, with the same idempotency key) and `updated_at` on payouts; each item's breakdown
(gross, commission, refunds, penalty share), so a payout's totals can be checked against its
items and the ledger (EARN-R3). A host has at most one payout in flight (`PENDING` or
`PROCESSING`): a partial unique index.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

STATUSES = ("PENDING", "PROCESSING", "COMPLETED", "FAILED")
IN_FLIGHT = ("PENDING", "PROCESSING")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


# The partial unique index's condition, as literal SQL. Upserts name the same text as their
# ON CONFLICT condition: with the values sent as parameters PostgreSQL cannot match the index
# once it plans the prepared statement generically (DECISIONS D78).
IN_FLIGHT_CONDITION = _in("status", IN_FLIGHT)


class Payout(Base):
    __tablename__ = "payouts"
    __table_args__ = (
        CheckConstraint(_in("status", STATUSES), name="status"),
        CheckConstraint("net_paise > 0", name="net_paise"),
        Index(
            "payouts_one_in_flight_per_host",
            "host_id",
            unique=True,
            postgresql_where=text(IN_FLIGHT_CONDITION),
        ),
        Index("payouts_host_idx", "host_id", text("created_at DESC")),
        Index("payouts_status_idx", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    host_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosts.id"))
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gross_paise: Mapped[int]
    commission_paise: Mapped[int]
    refunds_paise: Mapped[int]
    penalty_share_paise: Mapped[int]
    net_paise: Mapped[int]
    status: Mapped[str] = mapped_column(Text, server_default="PENDING", default="PENDING")
    provider_reference: Mapped[str | None] = mapped_column(Text)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PayoutItem(Base):
    """One booking's part of a payout: `amount_paise` (negative when it nets a refund taken
    after an earlier payout) and the breakdown it came from."""

    __tablename__ = "payout_items"
    __table_args__ = (Index("payout_items_booking_idx", "booking_id"),)

    payout_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payouts.id"), primary_key=True)
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), primary_key=True)
    amount_paise: Mapped[int]
    gross_paise: Mapped[int] = mapped_column(server_default="0", default=0)
    commission_paise: Mapped[int] = mapped_column(server_default="0", default=0)
    refunds_paise: Mapped[int] = mapped_column(server_default="0", default=0)
    penalty_share_paise: Mapped[int] = mapped_column(server_default="0", default=0)
