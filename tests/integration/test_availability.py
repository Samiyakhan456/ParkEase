"""Availability management (spec 8.5): weekly opening hours, blocked periods, the AVAIL-R5
conflict check against existing bookings, and the public availability answer (AVAIL-F4).

The frozen clock is Thursday 10 December 2026, 12:00 UTC (17:30 in India)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from tests.factories import (
    bearer,
    book,
    booking_body,
    create_user,
    insert_host,
    insert_listing,
    owner_headers,
)

API = "/api/v1"
IST = ZoneInfo("Asia/Kolkata")
WEEKDAYS_8_TO_8 = [{"day_of_week": day, "start": "08:00", "end": "20:00"} for day in range(5)]


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    """A time in December 2026, written in Indian time."""
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


def z(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture
def driver(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory))


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83, capacity=2)


@pytest.fixture
def owner(settings: Settings, session_factory: sessionmaker[Session], spot: uuid.UUID) -> Any:
    return owner_headers(settings, session_factory, spot)


def put_rules(
    client: TestClient, headers: dict[str, str], spot: uuid.UUID, rules: list[Any]
) -> Any:
    return client.put(
        f"{API}/listings/{spot}/availability/rules", headers=headers, json={"rules": rules}
    )


def add_block(
    client: TestClient, headers: dict[str, str], spot: uuid.UUID, start: datetime, end: datetime
) -> Any:
    return client.post(
        f"{API}/listings/{spot}/availability/blocks",
        headers=headers,
        json={"start": start.isoformat(), "end": end.isoformat(), "reason": "repainting"},
    )


def availability(client: TestClient, spot: uuid.UUID, start: datetime, end: datetime) -> Any:
    response = client.get(
        f"{API}/listings/{spot}/availability",
        params={"start": start.isoformat(), "end": end.isoformat()},
    )
    assert response.status_code == 200, response.text
    return response.json()


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# ---------- opening hours (AVAIL-F1, F2) ----------


def test_hours_default_to_open_around_the_clock_and_can_be_replaced_AVAIL_F2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    owner: dict[str, str],
    frozen_clock: datetime,
) -> None:
    path = f"{API}/listings/{spot}/availability/rules"
    fresh = client.get(path).json()  # public for a live listing
    assert fresh == {
        "listing_id": str(spot),
        "timezone": "Asia/Kolkata",
        "always_open": True,
        "rules": [],
    }
    rules = [
        {"day_of_week": 5, "start": "00:00", "end": "24:00"},
        *WEEKDAYS_8_TO_8,
        {"day_of_week": 5, "start": "00:00", "end": "24:00"},  # duplicates collapse
    ]
    response = put_rules(client, owner, spot, rules)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["always_open"] is False
    assert saved["rules"] == [
        *WEEKDAYS_8_TO_8,
        {"day_of_week": 5, "start": "00:00", "end": "24:00"},
    ]
    assert client.get(path).json() == saved

    with session_factory() as session:
        audit_row = session.execute(
            select(AuditLog).where(AuditLog.action == "availability.rules_replaced")
        ).scalar_one()
        assert audit_row.before == {"rules": []}
        assert len(audit_row.after["rules"]) == 6
        assert "availability.changed" in session.execute(select(OutboxEvent.topic)).scalars().all()

    assert put_rules(client, owner, spot, []).json()["always_open"] is True


@pytest.mark.parametrize(
    "rule",
    [
        {"day_of_week": 7, "start": "08:00", "end": "20:00"},
        {"day_of_week": 0, "start": "20:00", "end": "08:00"},  # overnight: two rules instead
        {"day_of_week": 0, "start": "08:00", "end": "08:00"},
        {"day_of_week": 0, "start": "8:00", "end": "20:00"},
        {"day_of_week": 0, "start": "08:00", "end": "24:01"},
        {"day_of_week": 0, "start": "08:00", "end": "20:00", "timezone": "UTC"},
    ],
)
def test_bad_rules_are_refused(
    client: TestClient, spot: uuid.UUID, owner: dict[str, str], rule: dict[str, Any]
) -> None:
    assert error(put_rules(client, owner, spot, [rule])) == (422, "VALIDATION_ERROR")


def test_bookings_must_fit_the_opening_hours_AVAIL_R2(
    client: TestClient,
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    put_rules(client, owner, spot, WEEKDAYS_8_TO_8)
    friday = (ist(11, 8), ist(11, 20))
    assert book(client, driver, spot, *friday).status_code == 201  # exactly the open hours
    late = book(client, driver, spot, ist(11, 19), ist(11, 20, 30))
    assert error(late) == (409, "NO_AVAILABILITY")
    assert late.json()["error"]["details"] == {"reason": "OUTSIDE_HOURS"}
    saturday = client.post(
        f"{API}/bookings/quote", json=booking_body(spot, ist(12, 10), ist(12, 11))
    ).json()
    assert (saturday["available"], saturday["free_slots"], saturday["reason"]) == (
        False,
        0,
        "OUTSIDE_HOURS",
    )


def test_hours_cannot_shut_out_existing_bookings_AVAIL_R5(
    client: TestClient,
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    held = book(client, driver, spot, ist(11, 9), ist(11, 11)).json()  # Friday 09:00-11:00
    cancelled = book(client, driver, spot, ist(14, 21), ist(14, 22)).json()  # Monday night
    client.post(f"{API}/bookings/{cancelled['id']}/cancel", headers=driver)

    refused = put_rules(client, owner, spot, [{"day_of_week": 4, "start": "10:00", "end": "18:00"}])
    assert error(refused) == (409, "AVAILABILITY_CONFLICT")
    assert refused.json()["error"]["details"] == {"booking_ids": [held["id"]]}
    assert client.get(f"{API}/listings/{spot}/availability/rules").json()["always_open"] is True

    # Hours that still cover the booking are fine; the cancelled one does not count.
    assert put_rules(client, owner, spot, WEEKDAYS_8_TO_8).status_code == 200


def test_lapsed_holds_do_not_stop_an_hours_change_AVAIL_R4(
    client: TestClient,
    spot: uuid.UUID,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    book(client, driver, spot, ist(12, 9), ist(12, 11))  # Saturday, never paid
    clock.advance(timedelta(minutes=11))
    owner = owner_headers(settings, session_factory, spot)
    assert put_rules(client, owner, spot, WEEKDAYS_8_TO_8).status_code == 200


# ---------- blocks (AVAIL-F3) ----------


def test_blocks_close_a_period_until_removed_AVAIL_F3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    created = add_block(client, owner, spot, ist(12, 9), ist(12, 18))
    assert created.status_code == 201, created.text
    block = created.json()
    assert (block["start"], block["end"], block["reason"]) == (
        z(ist(12, 9)),
        z(ist(12, 18)),
        "repainting",
    )
    blocked = book(client, driver, spot, ist(12, 17), ist(12, 19))
    assert error(blocked) == (409, "NO_AVAILABILITY")
    assert blocked.json()["error"]["details"] == {"reason": "BLOCKED"}

    listed = client.get(f"{API}/listings/{spot}/availability/blocks", headers=owner).json()
    assert [item["id"] for item in listed["items"]] == [block["id"]]

    path = f"{API}/listings/{spot}/availability/blocks/{block['id']}"
    assert client.delete(path, headers=owner).status_code == 204
    assert error(client.delete(path, headers=owner)) == (404, "NOT_FOUND")
    assert book(client, driver, spot, ist(12, 17), ist(12, 19)).status_code == 201
    with session_factory() as session:
        actions = session.execute(
            select(AuditLog.action).where(AuditLog.action.like("availability.%"))
        ).scalars()
        assert sorted(actions) == ["availability.block_added", "availability.block_removed"]


def test_blocks_cannot_cover_existing_bookings_AVAIL_R5(
    client: TestClient,
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    first = book(client, driver, spot, ist(12, 10), ist(12, 12)).json()
    second = book(client, driver, spot, ist(12, 11), ist(12, 13)).json()
    refused = add_block(client, owner, spot, ist(12, 11, 30), ist(12, 20))
    assert error(refused) == (409, "AVAILABILITY_CONFLICT")
    assert sorted(refused.json()["error"]["details"]["booking_ids"]) == sorted(
        [first["id"], second["id"]]
    )
    # Touching the end of a booking is not an overlap ([start, end)).
    assert add_block(client, owner, spot, ist(12, 13), ist(12, 20)).status_code == 201


def test_block_times_are_checked(
    client: TestClient, spot: uuid.UUID, owner: dict[str, str], frozen_clock: datetime
) -> None:
    past = add_block(client, owner, spot, frozen_clock - timedelta(days=2), frozen_clock)
    assert error(past) == (422, "INVALID_TIME_RANGE")
    backwards = add_block(client, owner, spot, ist(12, 18), ist(12, 9))
    assert error(backwards) == (422, "VALIDATION_ERROR")
    too_long = add_block(client, owner, spot, ist(12, 9), ist(12, 9) + timedelta(days=367))
    assert error(too_long) == (422, "VALIDATION_ERROR")
    # A block that started earlier but has not ended is accepted.
    assert (
        add_block(client, owner, spot, frozen_clock - timedelta(hours=1), ist(11, 9)).status_code
        == 201
    )


def test_only_the_owner_manages_availability(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    other_listing = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    other_host = owner_headers(settings, session_factory, other_listing)
    block = add_block(client, owner, spot, ist(12, 9), ist(12, 18)).json()
    blocks = f"{API}/listings/{spot}/availability/blocks"

    assert error(put_rules(client, other_host, spot, WEEKDAYS_8_TO_8)) == (404, "NOT_FOUND")
    assert error(add_block(client, other_host, spot, ist(13, 9), ist(13, 18))) == (404, "NOT_FOUND")
    assert error(client.get(blocks, headers=other_host)) == (404, "NOT_FOUND")
    other_blocks = f"{API}/listings/{other_listing}/availability/blocks/{block['id']}"
    assert error(client.delete(other_blocks, headers=other_host)) == (404, "NOT_FOUND")
    assert error(put_rules(client, driver, spot, WEEKDAYS_8_TO_8)) == (403, "FORBIDDEN")
    assert error(client.get(blocks)) == (401, "UNAUTHENTICATED")


# ---------- the availability answer (AVAIL-F4) ----------


def test_availability_counts_free_spaces_AVAIL_F4(
    client: TestClient, spot: uuid.UUID, driver: dict[str, str], frozen_clock: datetime
) -> None:
    window = (ist(12, 10), ist(12, 12))
    # Open around the clock and nothing booked: free from the start, beyond the look-ahead.
    assert availability(client, spot, *window)["next_free_windows"] == [
        {"start": z(window[0]), "end": None}
    ]
    assert availability(client, spot, *window) | {"next_free_windows": None} == {
        "listing_id": str(spot),
        "start": z(window[0]),
        "end": z(window[1]),
        "timezone": "Asia/Kolkata",
        "capacity": 2,
        "free_slots": 2,
        "available": True,
        "reason": None,
        "next_free_windows": None,
    }
    book(client, driver, spot, ist(12, 9), ist(12, 11))
    assert availability(client, spot, *window)["free_slots"] == 1
    later = book(client, driver, spot, ist(12, 11), ist(12, 13)).json()
    # 09-11 and 11-13 do not overlap: both use space 1, so space 2 is still free for 10-12.
    assert later["slot_index"] == 1
    assert availability(client, spot, *window)["free_slots"] == 1
    book(client, driver, spot, ist(12, 10, 30), ist(12, 11, 30))  # space 2
    full = availability(client, spot, *window)
    assert (full["free_slots"], full["available"], full["reason"]) == (0, False, "FULL")


def test_next_free_windows_skip_full_closed_and_blocked_periods_AVAIL_F4(
    client: TestClient,
    spot: uuid.UUID,
    owner: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    put_rules(client, owner, spot, WEEKDAYS_8_TO_8)
    for _ in range(2):  # both spaces taken on Friday morning
        book(client, driver, spot, ist(11, 8), ist(11, 10))
    add_block(client, owner, spot, ist(11, 15), ist(11, 16))
    answer = availability(client, spot, ist(11, 9), ist(11, 10))
    assert answer["reason"] == "FULL"
    # From the requested start onwards: the alternatives closest to what the driver asked for.
    assert answer["next_free_windows"] == [
        {"start": z(ist(11, 10)), "end": z(ist(11, 15))},  # Friday after the bookings
        {"start": z(ist(11, 16)), "end": z(ist(11, 20))},  # ... and after the block
        {"start": z(ist(14, 8)), "end": z(ist(14, 20))},  # closed at the weekend
        {"start": z(ist(15, 8)), "end": z(ist(15, 20))},
        {"start": z(ist(16, 8)), "end": z(ist(16, 20))},  # at most five
    ]
    # Asked about this evening, the windows start at the requested time.
    today = availability(client, spot, ist(10, 18), ist(10, 19))
    assert today["next_free_windows"][0] == {"start": z(ist(10, 18)), "end": z(ist(10, 20))}


def test_availability_reports_closed_windows(
    client: TestClient, spot: uuid.UUID, owner: dict[str, str], frozen_clock: datetime
) -> None:
    put_rules(client, owner, spot, WEEKDAYS_8_TO_8)
    add_block(client, owner, spot, ist(11, 9), ist(11, 12))
    outside = availability(client, spot, ist(12, 9), ist(12, 10))  # Saturday
    blocked = availability(client, spot, ist(11, 10), ist(11, 11))
    assert (outside["reason"], outside["free_slots"]) == ("OUTSIDE_HOURS", 0)
    assert (blocked["reason"], blocked["free_slots"]) == ("BLOCKED", 0)


def test_availability_checks_its_window_and_listing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    path = f"{API}/listings/{spot}/availability"
    backwards = client.get(
        path, params={"start": ist(12, 10).isoformat(), "end": ist(12, 9).isoformat()}
    )
    assert error(backwards) == (422, "INVALID_TIME_RANGE")
    too_long = client.get(
        path,
        params={
            "start": ist(12, 9).isoformat(),
            "end": (ist(12, 9) + timedelta(days=401)).isoformat(),
        },
    )
    assert error(too_long) == (422, "INVALID_TIME_RANGE")
    naive = client.get(path, params={"start": "2026-12-12T09:00:00", "end": "2026-12-12T10:00:00"})
    assert error(naive) == (422, "VALIDATION_ERROR")
    hidden = insert_listing(
        session_factory, insert_host(session_factory), 19.06, 72.83, is_active=False
    )
    gone = client.get(
        f"{API}/listings/{hidden}/availability",
        params={"start": ist(12, 9).isoformat(), "end": ist(12, 10).isoformat()},
    )
    assert error(gone) == (404, "NOT_FOUND")
