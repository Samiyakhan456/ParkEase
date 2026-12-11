"""Booking management (spec 8.6, 10) through the API against real PostgreSQL: quotes,
creation, validation, idempotency, reading, cancellation and reservation expiry."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.analytics import AnalyticsEvent
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.booking import service as booking_service
from app.modules.booking.models import Booking, BookingStatusHistory
from tests.factories import (
    bearer,
    book,
    booking_body,
    create_user,
    insert_host,
    insert_listing,
    owner_headers,
    window,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def driver(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory))


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


def listing(session_factory: sessionmaker[Session], **attributes: Any) -> uuid.UUID:
    """A live listing of a new verified host (hourly ₹50 unless given)."""
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, **attributes)


def bookings(session_factory: sessionmaker[Session]) -> list[Booking]:
    with session_factory() as session:
        return list(session.execute(select(Booking).order_by(Booking.created_at)).scalars())


def history(session_factory: sessionmaker[Session], booking_id: str) -> list[tuple[Any, ...]]:
    with session_factory() as session:
        rows = session.execute(
            select(
                BookingStatusHistory.from_status,
                BookingStatusHistory.to_status,
                BookingStatusHistory.actor,
                BookingStatusHistory.reason,
            )
            .where(BookingStatusHistory.booking_id == uuid.UUID(booking_id))
            .order_by(BookingStatusHistory.id)
        ).all()
        return [tuple(row) for row in rows]


def error_code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


# ---------- quotes ----------


def test_quote_prices_the_window_and_shows_the_terms_BOOK_F3(
    client: TestClient, session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    spot = listing(session_factory, price_hourly_paise=6000, capacity=3)
    start, end = window(frozen_clock, lasts=timedelta(hours=2, minutes=10))
    body = booking_body(spot, start, end)
    response = client.post(f"{API}/bookings/quote", json=body)  # no sign-in needed
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["price"] == {
        "units": 3,
        "unit": "hour",
        "unit_price_paise": 6000,
        "amount_paise": 18_000,
        "currency": "INR",
    }
    assert (quote["available"], quote["free_slots"], quote["reason"]) == (True, 3, None)
    assert quote["cancellation"] == {
        "full_refund_until": (start - timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
        "partial_refund_bps": 5000,
        "no_refund_from": start.isoformat().replace("+00:00", "Z"),
    }
    assert quote["overstay"] == {
        "grace_minutes": 10,
        "block_minutes": 15,
        "fee_per_block_paise": 5000,
    }
    assert quote["hold_minutes"] == 10
    assert bookings(session_factory) == []  # a quote reserves nothing


def test_quote_equals_the_booked_amount_BOOK_F3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(
        session_factory,
        price_hourly_paise=4500,
        price_daily_paise=30_000,
        price_monthly_paise=500_000,
    )
    cases = [
        ("HOURLY", frozen_clock + timedelta(hours=5), timedelta(hours=3, minutes=1)),
        ("DAILY", frozen_clock + timedelta(days=2), timedelta(days=2, hours=1)),
    ]
    for booking_type, start, length in cases:
        body = booking_body(spot, start, start + length, booking_type=booking_type)
        quoted = client.post(f"{API}/bookings/quote", json=body).json()["price"]
        booked = book(client, driver, spot, start, start + length, booking_type=booking_type)
        assert booked.status_code == 201, booked.text
        assert booked.json()["price"] == quoted
    assert [b.amount_paise for b in bookings(session_factory)] == [4 * 4500, 3 * 30_000]


def test_quote_reports_full_and_closed_windows(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    start, end = window(frozen_clock)
    assert book(client, driver, spot, start, end).status_code == 201
    quote = client.post(f"{API}/bookings/quote", json=booking_body(spot, start, end)).json()
    assert (quote["available"], quote["free_slots"], quote["reason"]) == (False, 0, "FULL")


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"vehicle_type": "VAN"}, "VALIDATION_ERROR"),  # the listing takes cars only
        ({"booking_type": "DAILY"}, "VALIDATION_ERROR"),  # not offered
        ({"booking_type": "WEEKLY"}, "VALIDATION_ERROR"),
        ({"start_time": "2026-12-09T10:00:00+00:00"}, "INVALID_TIME_RANGE"),  # past
        ({"end_time": "2026-12-11T12:00:00+00:00"}, "INVALID_TIME_RANGE"),  # end = start
        ({"start_time": "2026-12-11T12:00:00"}, "VALIDATION_ERROR"),  # no offset
        ({"surprise": 1}, "VALIDATION_ERROR"),
    ],
)
def test_quote_and_booking_validate_the_request_BOOK_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    overrides: dict[str, Any],
    code: str,
) -> None:
    spot = listing(session_factory)
    body = {**booking_body(spot, *window(frozen_clock)), **overrides}
    for path in ("/bookings/quote", "/bookings"):
        response = client.post(
            f"{API}{path}", json=body, headers={**driver, "Idempotency-Key": uuid.uuid4().hex}
        )
        assert error_code(response) == (422, code)
    assert bookings(session_factory) == []


def test_listings_that_are_not_live_cannot_be_quoted_or_booked_LIST_R3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    switched_off = listing(session_factory, is_active=False)
    unapproved = listing(session_factory, verification_status="PENDING")
    suspended_host = insert_listing(
        session_factory, insert_host(session_factory, status="SUSPENDED"), LAT, LNG
    )
    start, end = window(frozen_clock)
    for spot in (switched_off, unapproved, suspended_host, uuid.uuid4()):
        assert error_code(book(client, driver, spot, start, end)) == (404, "NOT_FOUND")
        quote = client.post(f"{API}/bookings/quote", json=booking_body(spot, start, end))
        assert error_code(quote) == (404, "NOT_FOUND")


# ---------- creation ----------


def test_booking_reserves_a_slot_and_holds_it_for_ten_minutes_BOOK_F1_F4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, price_hourly_paise=5000, capacity=2)
    start, end = window(frozen_clock)
    response = book(client, driver, spot, start, end)
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["status"] == "PENDING"
    assert created["slot_index"] == 1
    assert created["reserved_until"] == "2026-12-10T12:10:00Z"
    assert created["listing"]["id"] == str(spot)
    assert created["refund_if_cancelled_paise"] == 0  # nothing paid yet
    assert created["price"]["amount_paise"] == 10_000

    second = book(client, driver, spot, start, end).json()
    assert second["slot_index"] == 2  # capacity is managed per slot (spec 7.4)

    with session_factory() as session:
        stored = session.get(Booking, uuid.UUID(created["id"]))
        assert stored is not None
        snapshot = stored.pricing_snapshot
        assert snapshot["rates"] == {"HOURLY": 5000}
        assert snapshot["commission_bps"] == 1000
        assert snapshot["cancellation_policy"] == {
            "full_refund_hours_before": 2,
            "partial_refund_bps": 5000,
        }
        assert snapshot["penalty_policy"]["fee_per_block_paise"] == 5000
        audit_row = session.execute(
            select(AuditLog).where(AuditLog.action == "booking.created")
        ).scalars()
        assert len(list(audit_row)) == 2
        topics = session.execute(select(OutboxEvent.topic)).scalars().all()
        assert topics.count("booking.created") == 2
    assert history(session_factory, created["id"]) == [(None, "PENDING", "driver", None)]


def test_full_listing_answers_no_availability_and_records_the_conflict_AVAIL_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    start, end = window(frozen_clock)
    assert book(client, driver, spot, start, end).status_code == 201
    other = bearer(settings, create_user(session_factory))
    # Overlapping by one minute is still a conflict; touching is not ([start, end)).
    clash = book(client, other, spot, end - timedelta(minutes=1), end + timedelta(hours=1))
    assert error_code(clash) == (409, "NO_AVAILABILITY")
    assert clash.json()["error"]["details"] == {"reason": "FULL"}
    assert book(client, other, spot, end, end + timedelta(hours=1)).status_code == 201
    with session_factory() as session:
        conflicts = (
            session.execute(
                select(AnalyticsEvent).where(AnalyticsEvent.event_type == "BOOKING_CONFLICT")
            )
            .scalars()
            .all()
        )
        assert [(c.event_type, c.payload) for c in conflicts] == [
            ("BOOKING_CONFLICT", {"listing_id": str(spot), "reason": "FULL"})
        ]


def test_hosts_cannot_book_their_own_space(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    owner = owner_headers(settings, session_factory, spot)
    assert error_code(book(client, owner, spot, *window(frozen_clock))) == (403, "FORBIDDEN")


def test_booking_needs_a_signed_in_active_account(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    body = booking_body(spot, *window(frozen_clock))
    anonymous = client.post(f"{API}/bookings", json=body, headers={"Idempotency-Key": "k" * 10})
    assert error_code(anonymous) == (401, "UNAUTHENTICATED")
    suspended = bearer(settings, create_user(session_factory, status="SUSPENDED"))
    assert error_code(book(client, suspended, spot, *window(frozen_clock)))[0] == 403


# ---------- idempotency (spec 18 item 11) ----------


def test_same_key_and_body_returns_the_same_booking(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=5)
    start, end = window(frozen_clock)
    first = book(client, driver, spot, start, end, key="retry-key-0001")
    again = book(client, driver, spot, start, end, key="retry-key-0001")
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json() == first.json()
    assert "idempotent-replayed" not in first.headers
    assert again.headers["Idempotent-Replayed"] == "true"
    assert len(bookings(session_factory)) == 1


def test_same_key_with_another_body_is_refused(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=5)
    start, end = window(frozen_clock)
    assert book(client, driver, spot, start, end, key="retry-key-0002").status_code == 201
    changed = book(client, driver, spot, start, end + timedelta(hours=1), key="retry-key-0002")
    assert error_code(changed) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert len(bookings(session_factory)) == 1


def test_keys_belong_to_one_user_and_expire_after_a_day(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=5)
    start, end = window(frozen_clock, starts_in=timedelta(days=3))
    me = create_user(session_factory)
    other = bearer(settings, create_user(session_factory))
    first = book(client, bearer(settings, me), spot, start, end, key="shared-key-0003").json()
    theirs = book(client, other, spot, start, end, key="shared-key-0003").json()
    assert theirs["id"] != first["id"]  # another user's key is another key
    clock.advance(timedelta(hours=24, seconds=1))
    later = book(client, bearer(settings, me), spot, start, end, key="shared-key-0003").json()
    assert later["id"] != first["id"]  # an expired key is a new request
    assert len(bookings(session_factory)) == 3


def test_a_failed_attempt_leaves_the_key_free_for_a_retry(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    start, end = window(frozen_clock)
    holder = bearer(settings, create_user(session_factory))
    taken = book(client, holder, spot, start, end).json()
    assert book(client, driver, spot, start, end, key="after-cancel-04").status_code == 409
    client.post(f"{API}/bookings/{taken['id']}/cancel", headers=holder)
    retried = book(client, driver, spot, start, end, key="after-cancel-04")
    assert retried.status_code == 201, retried.text


@pytest.mark.parametrize("key", [None, "short", "has spaces in it", "x" * 129])
def test_the_idempotency_key_is_required_and_checked(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    key: str | None,
) -> None:
    spot = listing(session_factory)
    headers = driver if key is None else {**driver, "Idempotency-Key": key}
    response = client.post(
        f"{API}/bookings", json=booking_body(spot, *window(frozen_clock)), headers=headers
    )
    assert error_code(response) == (422, "VALIDATION_ERROR")
    assert "Idempotency-Key" in response.json()["error"]["message"]


# ---------- reading (BOOK-F7/F8/F9) ----------


def test_drivers_see_only_their_own_bookings(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=5)
    start, end = window(frozen_clock)
    mine = []
    for _ in range(3):
        mine.append(book(client, driver, spot, start, end).json())
        clock.advance(timedelta(seconds=1))  # newest first needs distinct creation times
    other = bearer(settings, create_user(session_factory))
    theirs = book(client, other, spot, start, end).json()

    page = client.get(f"{API}/bookings", headers=driver, params={"limit": 2}).json()
    assert page["total"] == 3
    assert [item["id"] for item in page["items"]] == [mine[2]["id"], mine[1]["id"]]
    assert client.get(f"{API}/bookings/{mine[0]['id']}", headers=driver).status_code == 200
    assert error_code(client.get(f"{API}/bookings/{theirs['id']}", headers=driver)) == (
        404,
        "NOT_FOUND",
    )
    assert client.get(f"{API}/bookings/{theirs['id']}", headers=admin).status_code == 200
    assert client.get(f"{API}/bookings/{uuid.uuid4()}", headers=driver).status_code == 404

    client.post(f"{API}/bookings/{mine[0]['id']}/cancel", headers=driver)
    cancelled = client.get(f"{API}/bookings", headers=driver, params={"status": "CANCELLED"})
    assert [item["id"] for item in cancelled.json()["items"]] == [mine[0]["id"]]
    assert (
        client.get(f"{API}/bookings", params={"status": "LOST"}, headers=driver).status_code == 422
    )


def test_hosts_see_the_bookings_of_their_listings_without_driver_details(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    host_id = insert_host(session_factory)
    first = insert_listing(session_factory, host_id, LAT, LNG, title="North gate", capacity=3)
    second = insert_listing(session_factory, host_id, LAT, LNG, title="South gate")
    elsewhere = listing(session_factory)
    start, end = window(frozen_clock)
    for spot in (first, first, second, elsewhere):
        assert book(client, driver, spot, start, end).status_code == 201
    host = owner_headers(settings, session_factory, first)

    page = client.get(f"{API}/hosts/me/bookings", headers=host).json()
    assert page["total"] == 3
    assert {item["listing_title"] for item in page["items"]} == {"North gate", "South gate"}
    assert set(page["items"][0]) == {
        "id",
        "listing_id",
        "listing_title",
        "slot_index",
        "booking_type",
        "start_time",
        "end_time",
        "vehicle_type",
        "status",
        "amount_paise",
        "currency",
        "created_at",
    }
    only_second = client.get(
        f"{API}/hosts/me/bookings", headers=host, params={"listing_id": str(second)}
    ).json()
    assert [item["listing_id"] for item in only_second["items"]] == [str(second)]
    foreign = client.get(
        f"{API}/hosts/me/bookings", headers=host, params={"listing_id": str(elsewhere)}
    ).json()
    assert foreign["items"] == []
    assert error_code(client.get(f"{API}/hosts/me/bookings", headers=driver)) == (
        403,
        "FORBIDDEN",
    )


# ---------- cancellation (BOOK-F6) ----------


def test_driver_cancels_an_unpaid_booking_and_frees_the_slot_BOOK_F6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    start, end = window(frozen_clock)
    created = book(client, driver, spot, start, end).json()
    response = client.post(
        f"{API}/bookings/{created['id']}/cancel", headers=driver, json={"reason": "plans changed"}
    )
    assert response.status_code == 200, response.text
    cancelled = response.json()
    assert (cancelled["status"], cancelled["refund_paise"]) == ("CANCELLED", 0)
    assert cancelled["cancel_reason"] == "plans changed"
    assert cancelled["cancelled_at"] == "2026-12-10T12:00:00Z"
    assert cancelled["reserved_until"] is None
    assert cancelled["refund_if_cancelled_paise"] is None
    assert history(session_factory, created["id"])[-1] == (
        "PENDING",
        "CANCELLED",
        "driver",
        "plans changed",
    )
    other = bearer(settings, create_user(session_factory))
    assert book(client, other, spot, start, end).status_code == 201  # the slot is free again

    again = client.post(f"{API}/bookings/{created['id']}/cancel", headers=driver)
    assert error_code(again) == (409, "INVALID_TRANSITION")


def test_admins_cancel_any_booking_with_a_reason_BOOK_R9(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    created = book(client, driver, listing(session_factory), *window(frozen_clock)).json()
    path = f"{API}/bookings/{created['id']}/cancel"
    assert error_code(client.post(path, headers=admin)) == (422, "VALIDATION_ERROR")
    response = client.post(path, headers=admin, json={"reason": "duplicate account"})
    assert response.status_code == 200, response.text
    assert history(session_factory, created["id"])[-1][2] == "admin"
    with session_factory() as session:
        row = session.execute(
            select(AuditLog).where(AuditLog.action == "booking.cancelled")
        ).scalar_one()
        assert row.actor_role == "ADMIN"
        assert row.after == {
            "status": "CANCELLED",
            "refund_paise": 0,
            "by": "admin",
            "reason": "duplicate account",
        }


# ---------- reservation expiry (AVAIL-R4, BOOK-F10) ----------


def test_a_lapsed_hold_never_blocks_a_new_booking_AVAIL_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory)
    start, end = window(frozen_clock)
    stale = book(client, driver, spot, start, end).json()
    clock.advance(timedelta(minutes=10))  # the hold ends now
    other = bearer(settings, create_user(session_factory))
    quote = client.post(f"{API}/bookings/quote", json=booking_body(spot, start, end)).json()
    assert quote["available"] is True  # reads ignore the lapsed hold even before it expires
    fresh = book(client, other, spot, start, end)
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["slot_index"] == 1
    assert history(session_factory, stale["id"])[-1] == (
        "PENDING",
        "EXPIRED",
        "system",
        "hold_expired",
    )


def test_the_worker_expires_lapsed_holds_BOOK_F10(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=3)
    start, end = window(frozen_clock)
    early = [book(client, driver, spot, start, end).json() for _ in range(2)]
    clock.advance(timedelta(minutes=5))
    late = book(client, driver, spot, start, end).json()
    clock.advance(timedelta(minutes=5))  # the first two lapse now; the third in 5 minutes

    with session_factory() as session:
        assert booking_service.expire_holds(session) == 2
        session.commit()
    statuses = {str(b.id): b.status for b in bookings(session_factory)}
    assert statuses == {early[0]["id"]: "EXPIRED", early[1]["id"]: "EXPIRED", late["id"]: "PENDING"}
    with session_factory() as session:
        assert booking_service.expire_holds(session) == 0  # nothing twice
        topics = session.execute(select(OutboxEvent.topic)).scalars().all()
        assert topics.count("booking.expired") == 2
    shown = client.get(f"{API}/bookings/{early[0]['id']}", headers=driver).json()
    assert (shown["status"], shown["reserved_until"]) == ("EXPIRED", None)


# ---------- rate limits (DECISIONS D36) ----------


def test_bookings_and_quotes_are_rate_limited(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=30)
    start, end = window(frozen_clock)
    created = [book(client, driver, spot, start, end).status_code for _ in range(21)]
    assert created == [201] * 20 + [429]  # 20 a minute per user
    body = booking_body(spot, start, end)
    quoted = [client.post(f"{API}/bookings/quote", json=body).status_code for _ in range(61)]
    assert quoted == [200] * 60 + [429]  # 60 a minute per IP
    limited = client.post(f"{API}/bookings/quote", json=body)
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert "Retry-After" in limited.headers
