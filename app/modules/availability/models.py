"""Availability tables (spec 7.2). Private to the Availability module.

Opening hours are stored as minutes after local midnight (0-1440) instead of the spec's `time`
columns: 24:00 (end of day) is valid in PostgreSQL but cannot be read into Python's `time`
(DECISIONS D34). The API still speaks "HH:MM", with "24:00" allowed as an end.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, SmallInteger, Text, func, text
from sqlalchemy.dialects.postgresql import TSTZRANGE, Range
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

DEFAULT_TIMEZONE = "Asia/Kolkata"


class AvailabilityRule(Base):
    """The listing is open on `day_of_week` (0 = Monday) from `start_minute` to `end_minute`
    local time. A listing without rules is open around the clock (spec 7.2)."""

    __tablename__ = "availability_rules"
    __table_args__ = (
        CheckConstraint("day_of_week BETWEEN 0 AND 6", name="day_of_week"),
        CheckConstraint(
            "start_minute >= 0 AND end_minute <= 1440 AND start_minute < end_minute",
            name="minutes",
        ),
        Index("availability_rules_spot_idx", "spot_id", "day_of_week"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id", ondelete="CASCADE"))
    day_of_week: Mapped[int] = mapped_column(SmallInteger)
    start_minute: Mapped[int] = mapped_column(SmallInteger)
    end_minute: Mapped[int] = mapped_column(SmallInteger)
    timezone: Mapped[str] = mapped_column(
        Text, server_default=DEFAULT_TIMEZONE, default=DEFAULT_TIMEZONE
    )


class AvailabilityBlock(Base):
    """The listing is closed during `period` ([start, end))."""

    __tablename__ = "availability_blocks"
    __table_args__ = (
        CheckConstraint("NOT isempty(period)", name="period"),
        Index("availability_blocks_spot_period_idx", "spot_id", "period", postgresql_using="gist"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id", ondelete="CASCADE"))
    period: Mapped[Range[datetime]] = mapped_column(TSTZRANGE)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
