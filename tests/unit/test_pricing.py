"""Pricing and booking-window rules (spec 2.3, 8.6): boundaries of every booking type."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.errors import AppError
from app.modules.booking.pricing import add_months, check_window, price

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 12, 9, 0, tzinfo=IST)


def _code(error: pytest.ExceptionInfo[AppError]) -> str:
    return error.value.code


@pytest.mark.parametrize(
    ("duration", "units"),
    [
        (timedelta(hours=1), 1),
        (timedelta(hours=1, seconds=1), 2),  # every started hour counts
        (timedelta(hours=2, minutes=30), 3),
        (timedelta(hours=24), 24),
    ],
)
def test_hourly_charges_every_started_hour_BOOK_F3(duration: timedelta, units: int) -> None:
    result = price("HOURLY", START, START + duration, 6000)
    assert (result.units, result.unit, result.amount_paise) == (units, "hour", units * 6000)


@pytest.mark.parametrize(
    ("duration", "units"),
    [
        (timedelta(hours=1), 1),  # a daily booking may be shorter than a day
        (timedelta(hours=24), 1),
        (timedelta(hours=24, minutes=1), 2),  # every started 24 hours counts
        (timedelta(days=30), 30),
    ],
)
def test_daily_charges_every_started_24_hours_BOOK_F3(duration: timedelta, units: int) -> None:
    result = price("DAILY", START, START + duration, 40_000)
    assert (result.units, result.unit, result.amount_paise) == (units, "day", units * 40_000)


@pytest.mark.parametrize(
    ("booking_type", "duration"),
    [("HOURLY", timedelta(hours=24, seconds=1)), ("DAILY", timedelta(days=30, seconds=1))],
)
def test_too_long_for_the_booking_type(booking_type: str, duration: timedelta) -> None:
    with pytest.raises(AppError) as error:
        price(booking_type, START, START + duration, 100)
    assert _code(error) == "INVALID_TIME_RANGE"


def test_monthly_ends_on_the_same_local_date_and_time_BOOK_F3() -> None:
    start = datetime(2027, 1, 15, 18, 30, tzinfo=IST)
    for months in (1, 6, 12):
        result = price("MONTHLY", start, add_months(start, months), 300_000)
        assert (result.units, result.unit, result.amount_paise) == (
            months,
            "month",
            months * 300_000,
        )
    assert add_months(start, 1) == datetime(2027, 2, 15, 18, 30, tzinfo=IST)


def test_months_end_on_the_last_day_when_the_date_does_not_exist() -> None:
    start = datetime(2027, 1, 31, 10, 0, tzinfo=IST)
    assert add_months(start, 1) == datetime(2027, 2, 28, 10, 0, tzinfo=IST)
    assert add_months(datetime(2028, 1, 31, 10, 0, tzinfo=IST), 1) == datetime(
        2028, 2, 29, 10, 0, tzinfo=IST
    )
    # Local calendar months, whatever zone the start is written in.
    as_utc = start.astimezone(UTC)
    assert add_months(as_utc, 1) == datetime(2027, 2, 28, 10, 0, tzinfo=IST)
    assert add_months(as_utc, 1).tzinfo == UTC


@pytest.mark.parametrize(
    "end",
    [
        datetime(2027, 2, 15, 18, 31, tzinfo=IST),  # a minute late
        datetime(2028, 2, 15, 18, 30, tzinfo=IST),  # 13 months
        datetime(2027, 1, 30, 18, 30, tzinfo=IST),  # not whole months
    ],
)
def test_monthly_needs_whole_calendar_months(end: datetime) -> None:
    with pytest.raises(AppError) as error:
        price("MONTHLY", datetime(2027, 1, 15, 18, 30, tzinfo=IST), end, 300_000)
    assert _code(error) == "INVALID_TIME_RANGE"
    assert error.value.details["one_month_end"] == "2027-02-15T18:30:00+05:30"


def test_valid_windows_pass_BOOK_R2() -> None:
    check_window(NOW, NOW + timedelta(hours=1), NOW)
    check_window(NOW - timedelta(seconds=60), NOW + timedelta(hours=1), NOW)  # 60 s leeway
    check_window(NOW + timedelta(days=365), NOW + timedelta(days=365, hours=1), NOW)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (NOW + timedelta(hours=2), NOW + timedelta(hours=2)),  # BOOK-R3: end after start
        (NOW + timedelta(hours=2), NOW + timedelta(hours=1)),
        (NOW - timedelta(seconds=61), NOW + timedelta(hours=1)),  # in the past
        (NOW + timedelta(days=365, seconds=1), NOW + timedelta(days=366)),  # too far ahead
        (NOW, NOW + timedelta(minutes=59)),  # shorter than an hour
    ],
)
def test_invalid_windows_are_refused_BOOK_R3(start: datetime, end: datetime) -> None:
    with pytest.raises(AppError) as error:
        check_window(start, end, NOW)
    assert _code(error) == "INVALID_TIME_RANGE"
