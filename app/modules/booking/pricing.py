"""Pricing and booking-window rules (spec 2.3, 8.6). Pure functions: no database, no clock.

* HOURLY: 1-24 hours, `ceil(duration_hours) x price_hourly`.
* DAILY: 1 hour to 30 days, `ceil(duration_days) x price_daily` (per started 24 hours).
* MONTHLY: 1-12 calendar months, `months x price_monthly`; the end is the same local date and
  time N months later (the last day of the month when that date does not exist).
* Every booking lasts at least 1 hour, starts no earlier than 60 seconds ago (BOOK-R3) and no
  later than a year ahead (DECISIONS D35).
"""

import calendar
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from app.core import platform_config as limits
from app.core.errors import AppError

LOCAL_TIMEZONE = ZoneInfo(limits.BOOKING_TIMEZONE)
MIN_DURATION = timedelta(minutes=limits.MIN_DURATION_MINUTES)
HOURLY_MAX = timedelta(hours=limits.HOURLY_MAX_HOURS)
DAILY_MAX = timedelta(days=limits.DAILY_MAX_DAYS)
MONTHLY_MAX_MONTHS = limits.MONTHLY_MAX_MONTHS
START_LEEWAY = timedelta(seconds=limits.START_LEEWAY_SECONDS)
MAX_ADVANCE = timedelta(days=limits.MAX_ADVANCE_DAYS)

BookingTypeName = Literal["HOURLY", "DAILY", "MONTHLY"]
Unit = Literal["hour", "day", "month"]
UNITS: dict[str, Unit] = {"HOURLY": "hour", "DAILY": "day", "MONTHLY": "month"}


@dataclass(frozen=True)
class Price:
    units: int
    unit: Unit
    unit_price_paise: int
    amount_paise: int


def invalid_time(message: str, **details: object) -> AppError:
    return AppError("INVALID_TIME_RANGE", message, 422, dict(details))


def add_months(start: datetime, months: int) -> datetime:
    """The same local date and time `months` later, clamped to the end of shorter months."""
    local = start.astimezone(LOCAL_TIMEZONE)
    month_index = local.month - 1 + months
    year, month = local.year + month_index // 12, month_index % 12 + 1
    day = min(local.day, calendar.monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day).astimezone(start.tzinfo)


def check_window(start: datetime, end: datetime, now: datetime) -> None:
    """BOOK-R2/R3 and the general limits that hold for every booking type."""
    if end <= start:
        raise invalid_time("The end must be later than the start.")
    if start < now - START_LEEWAY:
        raise invalid_time("The start is in the past. Choose a time from now on.")
    if start > now + MAX_ADVANCE:
        raise invalid_time("Bookings can start at most a year ahead.")
    if end - start < MIN_DURATION:
        raise invalid_time("A booking lasts at least 1 hour.")


def price(booking_type: str, start: datetime, end: datetime, rate_paise: int) -> Price:
    """The amount for [start, end) at `rate_paise` per unit; raises INVALID_TIME_RANGE when
    the duration does not fit the booking type."""
    duration = end - start
    if booking_type == "HOURLY":
        if duration > HOURLY_MAX:
            raise invalid_time("An hourly booking lasts at most 24 hours. Choose daily instead.")
        units = math.ceil(duration / timedelta(hours=1))
    elif booking_type == "DAILY":
        if duration > DAILY_MAX:
            raise invalid_time("A daily booking lasts at most 30 days. Choose monthly instead.")
        units = math.ceil(duration / timedelta(days=1))
    elif booking_type == "MONTHLY":
        units = next(
            (n for n in range(1, MONTHLY_MAX_MONTHS + 1) if add_months(start, n) == end), 0
        )
        if units == 0:
            raise invalid_time(
                "A monthly booking ends on the same date and time 1 to 12 months after it starts.",
                one_month_end=add_months(start, 1).isoformat(),
            )
    else:  # the request models allow only the three types
        raise ValueError(f"unknown booking type {booking_type}")
    return Price(
        units=units,
        unit=UNITS[booking_type],
        unit_price_paise=rate_paise,
        amount_paise=units * rate_paise,
    )


# ---------- overstay (spec 8.10, PEN-F1..F3) ----------

_MICROSECONDS_PER_MINUTE = 60_000_000


@dataclass(frozen=True)
class Overstay:
    late_minutes: Decimal  # beyond the grace period, 2 decimals
    blocks: int
    fee_paise: int


def overstay(
    scheduled_end: datetime,
    actual_exit: datetime,
    *,
    grace_minutes: int,
    block_minutes: int,
    fee_per_block_paise: int,
) -> Overstay:
    """The late fee for leaving at `actual_exit` (server time, PEN-R1):

        late_seconds = max(0, (exit - end) - grace)
        late_blocks  = ceil(late_seconds / block)
        late_fee     = late_blocks x fee_per_block

    Computed in whole microseconds, so 10 min 00 s after the end with a 10-minute grace is
    no fee and one microsecond more is a block."""
    late_us = (actual_exit - scheduled_end) // timedelta(microseconds=1)
    late_us = max(0, late_us - grace_minutes * _MICROSECONDS_PER_MINUTE)
    block_us = block_minutes * _MICROSECONDS_PER_MINUTE
    blocks = -(-late_us // block_us)
    minutes = (Decimal(late_us) / _MICROSECONDS_PER_MINUTE).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return Overstay(late_minutes=minutes, blocks=blocks, fee_paise=blocks * fee_per_block_paise)
