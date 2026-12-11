"""Payment tables (spec 7.2). Only the Payment module writes them (spec 6.2 rule 1).

`payments` holds one row per money movement: a booking's payment, a penalty (Gate 7), or a
refund linked to the payment it returns (PAY-R5). Its status changes, but every change is
also a new `payment_events` row, and `payment_events` and `ledger_entries` are append-only
(PAY-R6): a trigger refuses UPDATE and DELETE.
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

PAYMENT_STATUSES = (
    "CREATED",
    "PENDING",
    "AUTHORIZED",
    "CAPTURED",
    "FAILED",
    "REFUNDED",
    "PARTIALLY_REFUNDED",
    "WAIVED",  # a late fee an admin waived (spec 11.5; DECISIONS D63)
)
PAYMENT_TYPES = ("BOOKING", "PENALTY", "REFUND")
LEDGER_ENTRY_TYPES = (
    "CAPTURE",
    "COMMISSION",
    "RELEASE",
    "REFUND",
    "PENALTY",
    "PAYOUT",
    "ADJUSTMENT",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="amount"),
        CheckConstraint(_in("status", PAYMENT_STATUSES), name="status"),
        CheckConstraint(_in("payment_type", PAYMENT_TYPES), name="payment_type"),
        CheckConstraint(
            "payment_type <> 'REFUND' OR original_payment_id IS NOT NULL", name="refund_original"
        ),
        UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
        UniqueConstraint(
            "provider", "provider_transaction_id", name="uq_payments_provider_transaction"
        ),
        Index("payments_booking_idx", "booking_id"),
        Index("payments_user_idx", "user_id", text("created_at DESC")),
        Index("payments_original_idx", "original_payment_id"),
        # The worker's queue: refunds to pay out, captured payments whose booking is not
        # settled yet (spec 11.3 step 7, 11.4) and, from Gate 7, penalties to retry.
        Index(
            "payments_due_idx",
            "next_retry_at",
            postgresql_where=text("next_retry_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    amount_paise: Mapped[int]
    currency: Mapped[str] = mapped_column(Text, server_default="INR", default="INR")
    payment_type: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    provider_transaction_id: Mapped[str | None] = mapped_column(Text)
    # Where the driver pays (the provider's page, or ParkEase's own for the mock provider).
    checkout_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="CREATED", default="CREATED")
    idempotency_key: Mapped[str] = mapped_column(Text)
    original_payment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payments.id"))
    reason: Mapped[str | None] = mapped_column(Text)  # why a refund was made
    failure_reason: Mapped[str | None] = mapped_column(Text)
    # When the worker should look at this row again; NULL when nothing is left to do.
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_count: Mapped[int] = mapped_column(server_default="0", default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaymentEvent(Base):
    """Every status change and every provider event, in order (PAY-R6). The unique
    `(provider, provider_event_id)` makes a repeated webhook a no-op (PAY-R2/R3). Changes made
    by ParkEase itself carry an `internal:` event id."""

    __tablename__ = "payment_events"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_payment_events_provider_event"),
        Index("payment_events_payment_idx", "payment_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    payment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payments.id"))
    provider: Mapped[str] = mapped_column(Text)
    provider_event_id: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    anomaly: Mapped[str | None] = mapped_column(Text)  # OUT_OF_ORDER, AMOUNT_MISMATCH
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LedgerEntry(Base):
    """The immutable financial record (spec 8.12, PAY-R6). Accounts: PLATFORM_COMMISSION,
    PLATFORM_PENALTY, HOST_PENDING:<host_id>, HOST_AVAILABLE:<host_id>, HOST_PAID:<host_id>."""

    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint(_in("entry_type", LEDGER_ENTRY_TYPES), name="entry_type"),
        CheckConstraint("amount_paise <> 0", name="amount"),
        Index("ledger_entries_account_idx", "account", "id"),
        Index("ledger_entries_booking_idx", "booking_id"),
        Index("ledger_entries_payment_idx", "payment_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    payment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payments.id"))
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id"))
    account: Mapped[str] = mapped_column(Text)
    entry_type: Mapped[str] = mapped_column(Text)
    amount_paise: Mapped[int]
    ref: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
