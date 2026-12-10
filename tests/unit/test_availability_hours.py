"""Opening hours and interval arithmetic (spec 7.4, 8.5), and the free-capacity sweep."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.availability.service import WeeklyHours, covers, merge, subtract
from app.modules.booking.service import _full_periods

IST = ZoneInfo("Asia/Kolkata")
MONDAY = datetime(2026, 12, 14, tzinfo=IST)  # a Monday, local midnight


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return MONDAY + timedelta(days=day, hours=hour, minutes=minute)


def test_merge_joins_overlapping_and_touching_intervals() -> None:
    assert merge([(at(0, 9), at(0, 11)), (at(0, 8), at(0, 9)), (at(0, 12), at(0, 13))]) == [
        (at(0, 8), at(0, 11)),
        (at(0, 12), at(0, 13)),
    ]
    assert merge([(at(0, 9), at(0, 9))]) == []  # empty intervals vanish


def test_subtract_cuts_holes() -> None:
    day = [(at(0, 8), at(0, 20))]
    holes = [(at(0, 10), at(0, 11)), (at(0, 19), at(0, 22)), (at(0, 6), at(0, 7))]
    assert subtract(day, holes) == [(at(0, 8), at(0, 10)), (at(0, 11), at(0, 19))]
    assert subtract(day, [(at(0, 7), at(0, 21))]) == []
    assert subtract(day, []) == day


def test_no_rules_means_open_around_the_clock() -> None:
    hours = WeeklyHours()
    assert hours.always_open
    assert hours.covers(at(0, 0), at(30, 0))
    assert hours.open_intervals(at(0, 5), at(0, 6)) == [
        (at(0, 5).astimezone(UTC), at(0, 6).astimezone(UTC))
    ]


def test_rules_are_local_time_in_india() -> None:
    hours = WeeklyHours(((0, 8 * 60, 20 * 60),))  # Monday 08:00-20:00 IST
    assert hours.open_intervals(at(0, 0), at(1, 0)) == [
        (datetime(2026, 12, 14, 2, 30, tzinfo=UTC), datetime(2026, 12, 14, 14, 30, tzinfo=UTC))
    ]
    assert hours.covers(at(0, 8), at(0, 20))
    assert not hours.covers(at(0, 7, 59), at(0, 9))
    assert not hours.covers(at(0, 19), at(0, 20, 1))
    assert hours.covers(at(7, 9), at(7, 10))  # next Monday is open too
    assert not hours.covers(at(1, 9), at(1, 10))  # Tuesday has no rule


def test_24_00_joins_the_next_morning_for_overnight_hours() -> None:
    overnight = WeeklyHours(((0, 20 * 60, 24 * 60), (1, 0, 6 * 60)))  # Mon 20:00 to Tue 06:00
    assert overnight.covers(at(0, 22), at(1, 5))
    assert not overnight.covers(at(0, 22), at(1, 7))
    all_week = WeeklyHours(tuple((day, 0, 1440) for day in range(7)))
    assert all_week.covers(at(0, 0), at(30, 0))  # multi-day bookings across midnights


def test_covers_needs_one_unbroken_open_interval() -> None:
    split = [(at(0, 8), at(0, 12)), (at(0, 13), at(0, 18))]
    assert covers(split, at(0, 9), at(0, 11))
    assert not covers(split, at(0, 11), at(0, 14))


def test_full_periods_are_when_every_space_is_taken() -> None:
    bookings = [(at(0, 8), at(0, 12)), (at(0, 10), at(0, 14)), (at(0, 12), at(0, 13))]
    # Capacity 2: full while two bookings overlap (10-12, then 12-13 after one ends at 12).
    assert _full_periods(bookings, 2, at(0, 0), at(1, 0)) == [(at(0, 10), at(0, 13))]
    assert _full_periods(bookings, 3, at(0, 0), at(1, 0)) == []
    # Clipped to the horizon.
    assert _full_periods(bookings, 1, at(0, 9), at(0, 11)) == [(at(0, 9), at(0, 11))]
