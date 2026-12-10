"""Booking rules that involve money, policies and listings (spec 8.3, 8.6): refunds at every
policy boundary, snapshots, price and capacity changes, deactivation, the append-only history,
and booking without Redis."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.core.platform_config import PlatformConfigEntry
from app.main import create_app
from app.modules.booking import service as booking_service
from app.modules.booking.models import Booking
from app.worker import build_registry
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


def listing(session_factory: sessionmaker[Session], **attributes: Any) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, **attributes)


def confirm(session_factory: sessionmaker[Session], booking_id: str, *more: str) -> None:
    """What the Payment module will do in Gate 5: PENDING -> CONFIRMED (-> ...)."""
    with session_factory() as session:
        booking = session.get(Booking, uuid.UUID(booking_id), with_for_update=True)
        assert booking is not None
        for target in ("CONFIRMED", *more):
            booking_service.transition(session, booking, target, actor="payment")  # type: ignore[arg-type]
        session.commit()


def status_of(session_factory: sessionmaker[Session], booking_id: str) -> str:
    with session_factory() as session:
        booking = session.get(Booking, uuid.UUID(booking_id))
        assert booking is not None
        return booking.status


def run_worker(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


# ---------- BOOK-R7 refunds ----------

# Clock offsets from the booking's start, and the share refunded (snapshot: full refund until
# 2 h before, 50% until the start, nothing after).
REFUND_BOUNDARIES = [
    (timedelta(hours=-3), "full"),
    (timedelta(hours=-2), "full"),  # exactly 2 h before: still full
    (timedelta(hours=-2, seconds=1), "half"),
    (timedelta(seconds=-1), "half"),
    (timedelta(0), "none"),  # from the start: nothing
    (timedelta(hours=1), "none"),
]


def test_cancellation_refunds_at_each_policy_boundary_BOOK_R7(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, price_hourly_paise=4999, capacity=len(REFUND_BOUNDARIES))
    start, end = window(frozen_clock, lasts=timedelta(hours=3))
    user_id = create_user(session_factory)
    driver = bearer(settings, user_id)
    created = [book(client, driver, spot, start, end).json() for _ in REFUND_BOUNDARIES]
    for booking in created:
        confirm(session_factory, booking["id"])
    amount = 3 * 4999
    expected = {"full": amount, "half": amount * 5000 // 10_000, "none": 0}  # 7498: floored
    for booking, (offset, share) in zip(created, REFUND_BOUNDARIES, strict=True):
        clock.freeze(start + offset)
        driver = bearer(settings, user_id)  # a token valid at the new time
        shown = client.get(f"{API}/bookings/{booking['id']}", headers=driver).json()
        assert shown["refund_if_cancelled_paise"] == expected[share], offset
        cancelled = client.post(f"{API}/bookings/{booking['id']}/cancel", headers=driver)
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["refund_paise"] == expected[share], offset
    with session_factory() as session:
        events = session.execute(
            select(OutboxEvent.payload).where(OutboxEvent.topic == "booking.cancelled")
        ).scalars()
        assert sorted(event["refund_paise"] for event in events) == sorted(
            expected[share] for _, share in REFUND_BOUNDARIES
        )


def test_policy_changes_do_not_touch_existing_bookings_BOOK_R7(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=2)
    start, end = window(frozen_clock, starts_in=timedelta(days=2))
    user_id = create_user(session_factory)
    driver = bearer(settings, user_id)
    before = book(client, driver, spot, start, end).json()
    with session_factory() as session:
        session.add(
            PlatformConfigEntry(
                key="cancellation_policy",
                value={"full_refund_hours_before": 72, "partial_refund_bps": 2500},
            )
        )
        session.commit()
    after = book(client, driver, spot, start, end).json()
    assert before["cancellation"]["full_refund_until"] == "2026-12-12T10:00:00Z"
    assert after["cancellation"]["full_refund_until"] == "2026-12-09T12:00:00Z"
    for booking in (before, after):
        confirm(session_factory, booking["id"])
    clock.freeze(start - timedelta(hours=3))
    driver = bearer(settings, user_id)
    old = client.post(f"{API}/bookings/{before['id']}/cancel", headers=driver).json()
    new = client.post(f"{API}/bookings/{after['id']}/cancel", headers=driver).json()
    assert old["refund_paise"] == 10_000  # the old snapshot: still a full refund
    assert new["refund_paise"] == 2_500  # the new policy: 25% inside 72 hours


# ---------- LIST-R5 prices ----------


def test_price_changes_leave_existing_bookings_unchanged_LIST_R5(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, price_hourly_paise=5000, capacity=2)
    start, end = window(frozen_clock)
    booked = book(client, driver, spot, start, end).json()
    owner = owner_headers(settings, session_factory, spot)
    patched = client.patch(
        f"{API}/listings/{spot}", headers=owner, json={"price_hourly_paise": 9000}
    )
    assert patched.status_code == 200, patched.text

    shown = client.get(f"{API}/bookings/{booked['id']}", headers=driver).json()
    assert shown["price"]["amount_paise"] == 10_000
    assert shown["price"]["unit_price_paise"] == 5000
    quote = client.post(f"{API}/bookings/quote", json=booking_body(spot, start, end)).json()
    assert quote["price"]["amount_paise"] == 18_000


# ---------- LIST-R6 capacity ----------


def test_capacity_cannot_drop_below_a_booked_slot_LIST_R6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=4)
    start, end = window(frozen_clock)
    slots = [book(client, driver, spot, start, end).json() for _ in range(3)]  # slots 1-3
    owner = owner_headers(settings, session_factory, spot)
    path = f"{API}/listings/{spot}"

    refused = client.patch(path, headers=owner, json={"capacity": 2})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "CAPACITY_CONFLICT"
    assert refused.json()["error"]["details"] == {"highest_booked_slot": 3}
    assert client.patch(path, headers=owner, json={"capacity": 3}).status_code == 200

    client.post(f"{API}/bookings/{slots[2]['id']}/cancel", headers=driver)
    assert client.patch(path, headers=owner, json={"capacity": 2}).json()["capacity"] == 2
    assert client.patch(path, headers=owner, json={"capacity": 6}).status_code == 200


def test_capacity_check_counts_parked_cars_but_not_ended_or_lapsed_bookings_LIST_R6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=3)
    start, end = window(frozen_clock, starts_in=timedelta(hours=1))
    first, second, third = (book(client, driver, spot, start, end).json() for _ in range(3))
    confirm(session_factory, first["id"], "CHECKED_IN")  # slot 1: parked
    confirm(session_factory, second["id"])  # slot 2: confirmed; slot 3 stays an unpaid hold
    clock.freeze(end + timedelta(minutes=30))  # all ended; the slot-1 car overstays
    owner = owner_headers(settings, session_factory, spot)
    assert third["slot_index"] == 3
    assert (
        client.patch(f"{API}/listings/{spot}", headers=owner, json={"capacity": 1}).status_code
        == 200
    )
    with session_factory() as session:
        assert booking_service.highest_booked_slot(session, spot) == 1


# ---------- LIST-R3/R4 deactivation ----------


def test_deactivation_honours_existing_bookings_by_default_LIST_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=2)
    start, end = window(frozen_clock)
    booked = book(client, driver, spot, start, end).json()
    confirm(session_factory, booked["id"])
    owner = owner_headers(settings, session_factory, spot)
    assert client.post(f"{API}/listings/{spot}/deactivate", headers=owner).status_code == 200
    run_worker(session_factory)
    assert status_of(session_factory, booked["id"]) == "CONFIRMED"
    assert book(client, driver, spot, start, end).status_code == 404  # LIST-R3


def test_cancel_existing_cancels_unstarted_bookings_with_a_full_refund_LIST_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot = listing(session_factory, capacity=3, price_hourly_paise=5000)
    start, end = window(frozen_clock, starts_in=timedelta(hours=1))
    unpaid, paid, parked = (book(client, driver, spot, start, end).json() for _ in range(3))
    confirm(session_factory, paid["id"])
    confirm(session_factory, parked["id"], "CHECKED_IN")
    owner = owner_headers(settings, session_factory, spot)
    response = client.post(
        f"{API}/listings/{spot}/deactivate", headers=owner, json={"cancel_existing": True}
    )
    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False

    run_worker(session_factory)
    assert status_of(session_factory, unpaid["id"]) == "CANCELLED"
    assert status_of(session_factory, paid["id"]) == "CANCELLED"
    assert status_of(session_factory, parked["id"]) == "CHECKED_IN"  # cannot be cancelled
    with session_factory() as session:
        events = session.execute(
            select(OutboxEvent.payload).where(OutboxEvent.topic == "booking.cancelled")
        ).scalars()
        refunds = {event["booking_id"]: (event["refund_paise"], event["by"]) for event in events}
    assert refunds == {unpaid["id"]: (0, "host"), paid["id"]: (10_000, "host")}  # full refund

    # Idempotent, and asking again on a listing that is already off works too.
    again = client.post(
        f"{API}/listings/{spot}/deactivate", headers=owner, json={"cancel_existing": True}
    )
    assert again.status_code == 200
    run_worker(session_factory)
    with session_factory() as session:
        count = session.scalar(
            text("SELECT count(*) FROM booking_status_history WHERE to_status = 'CANCELLED'")
        )
        assert count == 2


# ---------- BOOK-R9 history ----------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE booking_status_history SET actor = 'someone else'",
        "DELETE FROM booking_status_history",
    ],
)
def test_status_history_is_append_only_BOOK_R9(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    statement: str,
) -> None:
    book(client, driver, listing(session_factory), *window(frozen_clock))
    with session_factory() as session, pytest.raises(DBAPIError, match="append-only"):
        session.execute(text(statement))


# ---------- spec 13: bookings without Redis ----------


def test_booking_works_without_redis(
    session_factory: sessionmaker[Session], settings: Settings, frozen_clock: datetime
) -> None:
    spot = listing(session_factory)
    without_redis = settings.model_copy(update={"redis_url": ""})
    driver = bearer(settings, create_user(session_factory))
    with TestClient(create_app(without_redis)) as client:
        created = book(client, driver, spot, *window(frozen_clock))
        assert created.status_code == 201, created.text
        clash = book(client, driver, spot, *window(frozen_clock))
        assert clash.status_code == 409
