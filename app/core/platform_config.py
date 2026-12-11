"""Runtime business policy (spec 7.3): rows in `platform_config` override the defaults here.

Policies are read once per business operation (one small query) and copied into each
booking's `pricing_snapshot`, so a later change never alters an existing booking (LIST-R5,
BOOK-R7). A missing or malformed row falls back to its default and is logged, so a
configuration mistake never stops bookings. Admins edit the rows from Gate 8 (audited).

`nearby_cache_ttl_seconds` stays an environment setting (DECISIONS D26), and so does
`qr_active_kid` (with the signing secrets it names). `risk_rules` holds the thresholds of the
risk rules (spec 8.14).
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import DateTime, ForeignKey, Text, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.db import Base
from app.core.logging import get_logger

log = get_logger("app.platform_config")

# Fixed booking limits (spec 2.3); not runtime-tunable. The Booking module enforces them and
# `/config/public` publishes them.
BOOKING_TIMEZONE = "Asia/Kolkata"
MIN_DURATION_MINUTES = 60
HOURLY_MAX_HOURS = 24
DAILY_MAX_DAYS = 30
MONTHLY_MAX_MONTHS = 12
MAX_ADVANCE_DAYS = 365
START_LEEWAY_SECONDS = 60


class PlatformConfigEntry(Base):
    __tablename__ = "platform_config"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CancellationPolicy(_Frozen):
    """Spec 2.3: full refund until `full_refund_hours_before` the start, then
    `partial_refund_bps` of the amount until the start, nothing after."""

    full_refund_hours_before: int = Field(2, ge=0, le=720)
    partial_refund_bps: int = Field(5000, ge=0, le=10_000)


class PenaltyPolicy(_Frozen):
    """Spec 2.3 / 8.10: overstay grace, then a fee per started block."""

    grace_minutes: int = Field(10, ge=0, le=1440)
    block_minutes: int = Field(15, ge=1, le=1440)
    fee_per_block_paise: int = Field(5000, ge=0, le=10_000_000)


class RiskRules(_Frozen):
    """Thresholds of the risk rules (spec 8.14); a stored `risk_rules` row may set some of them,
    the rest keep these defaults."""

    failed_scans: int = Field(5, ge=1)  # RISK_FAILED_QR_SCANS: at least this many...
    failed_scans_minutes: int = Field(10, ge=1, le=1440)  # ...within this many minutes
    duplicate_bookings: int = Field(3, ge=2)  # RISK_DUPLICATE_BOOKING
    duplicate_booking_minutes: int = Field(10, ge=1, le=1440)
    bookings_per_hour: int = Field(10, ge=1)  # RISK_SUSPICIOUS_BOOKING_PATTERN: more than this
    short_booking_minutes: int = Field(60, ge=1, le=1440)  # a "very short" booking lasts at most
    short_cancellations: int = Field(5, ge=1)  # this many short bookings cancelled...
    short_cancellation_hours: int = Field(24, ge=1, le=720)  # ...within this many hours
    payment_failures: int = Field(3, ge=1)  # RISK_PAYMENT_FAILURES
    payment_failure_minutes: int = Field(30, ge=1, le=1440)
    cancellation_rate_bps: int = Field(5000, ge=0, le=10_000)  # RISK_CANCELLATION_PATTERN: above
    cancellation_sample: int = Field(10, ge=1, le=100)  # over the last this many bookings...
    cancellation_minimum: int = Field(5, ge=1, le=100)  # ...once there are at least this many
    listings_per_day: int = Field(5, ge=1)  # RISK_HOST_LISTING_ABUSE: more than this in 24 h
    duplicate_listing_metres: int = Field(10, ge=0, le=1000)  # another host's listing this close
    rejected_listings: int = Field(3, ge=1)  # this many of the host's listings rejected


class Policies(_Frozen):
    reservation_ttl_minutes: int = Field(10, ge=1, le=60)
    commission_bps_default: int = Field(1000, ge=0, le=10_000)
    penalty_host_share_bps: int = Field(8000, ge=0, le=10_000)
    cancellation_policy: CancellationPolicy = CancellationPolicy()
    penalty_policy: PenaltyPolicy = PenaltyPolicy()
    entry_early_minutes: int = Field(15, ge=0, le=1440)
    exit_allowance_hours: int = Field(24, ge=0, le=720)
    min_payout_paise: int = Field(10_000, ge=0)
    risk_rules: RiskRules = RiskRules()


DEFAULTS = Policies()


def load_policies(session: Session) -> Policies:
    """The current policies: stored values where valid, defaults elsewhere."""
    rows = session.execute(
        select(PlatformConfigEntry.key, PlatformConfigEntry.value).where(
            PlatformConfigEntry.key.in_(Policies.model_fields)
        )
    ).all()
    values: dict[str, Any] = {}
    for key, value in rows:
        try:  # validate each key alone, so one bad row does not discard the others
            Policies.model_validate({key: value})
        except ValidationError:
            log.warning("platform_config.invalid_value", key=key)
            continue
        values[key] = value
    return Policies.model_validate(values)
