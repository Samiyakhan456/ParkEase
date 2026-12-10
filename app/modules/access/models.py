"""Access tables (spec 7.2, 12). Only the Access module writes them (spec 6.2 rule 1).

A host's listing has gates; each gate has scanner devices whose API keys are stored hashed.
Every confirmed booking gets one QR credential (its id is the token's `tid`). `entry_logs`
records every scan attempt and override, successful or not (ACCESS-R1); it is append-only,
and a partial unique index allows one successful ENTRY and one successful EXIT per booking
(QR-R8).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

CREDENTIAL_STATUSES = ("ACTIVE", "REVOKED")
SCAN_ACTIONS = ("ENTRY", "EXIT")
OVERRIDE_ACTIONS = ("OVERRIDE_ENTRY", "OVERRIDE_EXIT")
FAILURE_REASONS = (
    "INVALID_SIGNATURE",
    "EXPIRED_QR",
    "BOOKING_NOT_CONFIRMED",
    "ALREADY_CHECKED_IN",
    "NOT_CHECKED_IN",
    "BOOKING_NOT_FOUND",
    "QR_REVOKED",
    "INVALID_ACCESS_WINDOW",
    "DUPLICATE_REQUEST",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Gate(Base):
    __tablename__ = "gates"
    __table_args__ = (Index("gates_spot_idx", "spot_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id"))
    name: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScannerDevice(Base):
    __tablename__ = "scanner_devices"
    __table_args__ = (Index("scanner_devices_gate_idx", "gate_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gates.id"))
    name: Mapped[str] = mapped_column(Text)
    # SHA-256 of the key (the key is 256 random bits, so a fast hash is enough and lets the
    # key be looked up); the key itself is shown once and never stored (spec 12.4).
    api_key_hash: Mapped[str] = mapped_column(Text, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QrCredential(Base):
    """One per booking (DECISIONS D54): its id is the token's `tid`."""

    __tablename__ = "qr_credentials"
    __table_args__ = (
        CheckConstraint(_in("status", CREDENTIAL_STATUSES), name="status"),
        CheckConstraint("valid_until > valid_from", name="validity"),
        CheckConstraint(
            "(status = 'REVOKED') = (revoked_at IS NOT NULL)", name="revoked_at_when_revoked"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), unique=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kid: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="ACTIVE", default="ACTIVE")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(Text)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EntryLog(Base):
    """Every scan attempt and override (ACCESS-R1), with server time (ACCESS-R2).
    `spot_id` (the listing) is an addition to the spec's table, so hosts can be shown the
    attempts at their listings, including unreadable codes (DECISIONS D56)."""

    __tablename__ = "entry_logs"
    __table_args__ = (
        CheckConstraint(_in("action", SCAN_ACTIONS + OVERRIDE_ACTIONS), name="action"),
        CheckConstraint(
            f"reason_if_failed IS NULL OR {_in('reason_if_failed', FAILURE_REASONS)}",
            name="reason",
        ),
        CheckConstraint("success = (reason_if_failed IS NULL)", name="reason_when_failed"),
        CheckConstraint(
            "(action IN ('OVERRIDE_ENTRY', 'OVERRIDE_EXIT')) = (actor_user_id IS NOT NULL)",
            name="override_has_actor",
        ),
        # QR-R8: one successful entry and one successful exit per booking, whatever races.
        Index(
            "entry_logs_one_success_per_action",
            "booking_id",
            "action",
            unique=True,
            postgresql_where=text("success AND action IN ('ENTRY', 'EXIT')"),
        ),
        Index("entry_logs_scanner_request_idx", "scanner_id", "request_id"),
        Index("entry_logs_spot_idx", "spot_id", "id"),
        Index("entry_logs_booking_idx", "booking_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    booking_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("bookings.id"))
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id"))
    gate_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("gates.id"))
    scanner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("scanner_devices.id"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    action: Mapped[str] = mapped_column(Text)
    success: Mapped[bool] = mapped_column(Boolean)
    reason_if_failed: Mapped[str | None] = mapped_column(Text)
    token_id: Mapped[uuid.UUID | None]
    request_id: Mapped[str] = mapped_column(Text)
    override_reason: Mapped[str | None] = mapped_column(Text)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
