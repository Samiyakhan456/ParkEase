"""Booking tables (spec 7.2). Private to the Booking module (BOOK-R1).

THE double-booking guard is `bookings_no_overlap`: no two inventory-holding bookings may
overlap on the same capacity slot of a listing (spec 7.4, AVAIL-R1). Correctness depends on
it alone; application checks only make conflicts rarer.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

BOOKING_STATUSES = (
    "PENDING",
    "CONFIRMED",
    "CHECKED_IN",
    "COMPLETED",
    "CANCELLED",
    "EXPIRED",
    "FAILED",
)
HOLDING_STATUSES = ("PENDING", "CONFIRMED", "CHECKED_IN")  # statuses that hold inventory
BOOKING_TYPES = ("HOURLY", "DAILY", "MONTHLY")
VEHICLE_TYPES = ("BIKE", "CAR", "SUV", "VAN")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


PERIOD_SQL = "tstzrange(start_time, end_time, '[)')"


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("end_time > start_time", name="time_range"),  # BOOK-R3
        CheckConstraint("slot_index >= 1", name="slot_index"),
        CheckConstraint("amount_paise > 0", name="amount"),
        CheckConstraint(_in("status", BOOKING_STATUSES), name="status"),
        CheckConstraint(_in("booking_type", BOOKING_TYPES), name="booking_type"),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        ExcludeConstraint(
            ("spot_id", "="),
            ("slot_index", "="),
            (text(PERIOD_SQL), "&&"),
            name="bookings_no_overlap",
            using="gist",
            where=text(_in("status", HOLDING_STATUSES)),
        ),
        Index("bookings_user_idx", "user_id", text("created_at DESC")),
        Index("bookings_spot_time_idx", "spot_id", text(PERIOD_SQL), postgresql_using="gist"),
        Index(
            "bookings_pending_expiry_idx",
            "reserved_until",
            postgresql_where=text("status = 'PENDING'"),
        ),
        # The notification jobs (spec 8.13): bookings starting soon, and drivers overstaying.
        Index(
            "bookings_confirmed_start_idx",
            "start_time",
            postgresql_where=text("status = 'CONFIRMED'"),
        ),
        Index(
            "bookings_checked_in_end_idx",
            "end_time",
            postgresql_where=text("status = 'CHECKED_IN'"),
        ),
        Index(  # the no-show job (DECISIONS D75)
            "bookings_confirmed_unmarked_end_idx",
            "end_time",
            postgresql_where=text("status = 'CONFIRMED' AND no_show_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id"))
    slot_index: Mapped[int]  # inventory is managed per capacity slot (spec 7.4)
    booking_type: Mapped[str] = mapped_column(Text)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, server_default="PENDING", default="PENDING")
    vehicle_type: Mapped[str] = mapped_column(Text)
    amount_paise: Mapped[int]  # the price at booking time
    # Rates, computation, cancellation and overstay policies, commission (LIST-R5, BOOK-R7).
    pricing_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # The booking's payment (spec 7.2). bookings and payments refer to each other, so this
    # foreign key is added after both tables exist (use_alter) and checked at commit: the
    # booking is inserted with its payment's id already set and the payment row follows in
    # the same transaction. Updating the just-inserted booking instead made the 100-parallel
    # booking test time out (DECISIONS D48).
    payment_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "payments.id",
            use_alter=True,
            name="fk_bookings_payment_intent_id_payments",
            deferrable=True,
            initially="DEFERRED",
        )
    )
    # The booking's QR pass (spec 12), set by `link_qr_credential` when Access issues it.
    qr_credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("qr_credentials.id", use_alter=True, name="fk_bookings_qr_credential_id")
    )
    reserved_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    late_minutes: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default="0", default=Decimal("0")
    )
    late_fee_paise: Mapped[int] = mapped_column(server_default="0", default=0)
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A confirmed booking whose pass expired unused (D75); the status stays CONFIRMED.
    no_show_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BookingStatusHistory(Base):
    """Every lifecycle transition (BOOK-R9). Append-only: a trigger refuses UPDATE and
    DELETE."""

    __tablename__ = "booking_status_history"
    __table_args__ = (Index("booking_status_history_booking_idx", "booking_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"))
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)  # driver, host, admin, system, payment, access
    reason: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
