"""Risk rules from outbox events, and the admin review queue (spec 8.14: RISK-F1..F4,
RISK-R1, RISK-R2) against real PostgreSQL."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock, outbox
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.core.platform_config import PlatformConfigEntry
from app.modules.host.models import Host
from app.modules.identity.models import User
from app.modules.listing.models import ParkingSpot
from app.modules.risk import rules
from app.modules.risk import service as risk_service
from app.modules.risk.models import RiskFlag, RiskSignal
from app.worker import build_registry
from tests.factories import (
    bearer,
    create_user,
    generic_plan_sessions,
    insert_booking,
    insert_host,
    insert_listing,
    paid_booking,
    qr_token,
    scan,
    scanner_key,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def user_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def admin_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, roles=("ADMIN",))


@pytest.fixture
def admin(settings: Settings, admin_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, admin_id)


@pytest.fixture
def host_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


@pytest.fixture
def spot(session_factory: sessionmaker[Session], host_id: uuid.UUID) -> uuid.UUID:
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement", capacity=5)


def emit(session_factory: sessionmaker[Session], topic: str, payload: dict[str, Any]) -> None:
    with session_factory() as session:
        outbox.publish(session, topic, payload)
        session.commit()
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def flags(session_factory: sessionmaker[Session], rule: str | None = None) -> list[RiskFlag]:
    with session_factory() as session:
        statement = select(RiskFlag).order_by(RiskFlag.created_at, RiskFlag.id)
        if rule is not None:
            statement = statement.where(RiskFlag.rule_code == rule)
        found = list(session.scalars(statement))
        session.expunge_all()
        return found


def failed_payment(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> None:
    emit(
        session_factory,
        "payment.failed",
        {"payment_id": str(uuid.uuid4()), "booking_id": str(uuid.uuid4()), "user_id": str(user_id)},
    )


def review(client: TestClient, admin: dict[str, str], flag_id: uuid.UUID, **body: Any) -> Any:
    return client.post(f"{API}/admin/risk/flags/{flag_id}/review", headers=admin, json=body)


def user_status(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> str:
    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        return user.status


# ---------- one open flag per rule and subject; only flags ----------


def test_repeated_payment_failures_raise_one_flag_and_never_suspend_RISK_R1_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    for _ in range(2):
        failed_payment(session_factory, user_id)
    assert flags(session_factory) == []
    failed_payment(session_factory, user_id)
    (flag,) = flags(session_factory)
    assert (flag.rule_code, flag.subject_type, flag.subject_id) == (
        "RISK_PAYMENT_FAILURES",
        "user",
        user_id,
    )
    assert (flag.status, flag.hits, flag.score, flag.source) == ("OPEN", 1, 50, "RULE")
    assert flag.details == {"failed_payments": 3, "window_minutes": 30}
    failed_payment(session_factory, user_id)
    (flag,) = flags(session_factory)  # RISK-R2: the open flag gets the hit
    assert (flag.hits, flag.score) == (2, 60)
    assert user_status(session_factory, user_id) == "ACTIVE"  # RISK-R1

    # A replayed event is not counted twice.
    with session_factory() as session:
        last = session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.topic == "payment.failed")
            .order_by(OutboxEvent.id.desc())
        ).first()
        assert last is not None
        last.status = "PENDING"
        session.commit()
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    assert flags(session_factory)[0].hits == 2

    # Dismissed: the failures it saw do not flag again; three new ones do.
    dismissed = review(client, admin, flag.id, action="dismiss", note="Card was expired.")
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["status"] == "DISMISSED"
    clock.advance(timedelta(seconds=1))
    failed_payment(session_factory, user_id)
    assert len(flags(session_factory)) == 1
    clock.advance(timedelta(seconds=1))
    failed_payment(session_factory, user_id)
    failed_payment(session_factory, user_id)
    assert [f.status for f in flags(session_factory)] == ["DISMISSED", "OPEN"]

    # Outside the window, failures stop counting.
    clock.advance(timedelta(minutes=31))
    for _ in range(2):
        failed_payment(session_factory, user_id)
    assert flags(session_factory)[1].hits == 1


def test_thresholds_come_from_platform_config(
    session_factory: sessionmaker[Session], user_id: uuid.UUID, frozen_clock: datetime
) -> None:
    with session_factory() as session:
        session.add(PlatformConfigEntry(key="risk_rules", value={"payment_failures": 1}))
        session.commit()
    failed_payment(session_factory, user_id)
    assert [f.rule_code for f in flags(session_factory)] == ["RISK_PAYMENT_FAILURES"]


# ---------- bookings ----------


def test_RISK_DUPLICATE_BOOKING_and_many_bookings_in_an_hour(
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    start = frozen_clock + timedelta(days=1)

    def created(listing: uuid.UUID, offset_hours: float = 0) -> None:
        begins = start + timedelta(hours=offset_hours)
        emit(
            session_factory,
            "booking.created",
            {
                "booking_id": str(uuid.uuid4()),
                "listing_id": str(listing),
                "user_id": str(user_id),
                "start": begins.isoformat(),
                "end": (begins + timedelta(hours=2)).isoformat(),
            },
        )

    created(spot)
    created(spot, 5)  # not overlapping
    created(spot, 1)
    assert flags(session_factory) == []
    created(spot, 0.5)  # the third overlapping the first
    (duplicate,) = flags(session_factory, "RISK_DUPLICATE_BOOKING")
    assert duplicate.details is not None
    assert (duplicate.details["attempts"], duplicate.details["listing_id"]) == (3, str(spot))

    for _ in range(6):
        created(uuid.uuid4(), 48)
    assert flags(session_factory, "RISK_SUSPICIOUS_BOOKING_PATTERN") == []  # ten in the hour
    created(uuid.uuid4(), 48)
    (many,) = flags(session_factory, "RISK_SUSPICIOUS_BOOKING_PATTERN")
    assert many.details is not None
    assert (many.details["reasons"], many.details["bookings_last_hour"]) == (["many_bookings"], 11)


def test_RISK_CANCELLATION_PATTERN_and_short_bookings_cancelled(
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    day = datetime(2026, 12, 20, 6, tzinfo=UTC)
    bookings = []
    for index, status in enumerate(["COMPLETED", "COMPLETED", "CANCELLED", "CANCELLED"]):
        begins = day + timedelta(days=index)  # two hours: not "very short"
        bookings.append(
            insert_booking(
                session_factory, spot, user_id, begins, begins + timedelta(hours=2), status=status
            )
        )

    def cancelled(booking_id: uuid.UUID, by: str = "driver") -> None:
        emit(
            session_factory,
            "booking.cancelled",
            {"booking_id": str(booking_id), "user_id": str(user_id), "by": by, "from": "CONFIRMED"},
        )

    cancelled(bookings[3])
    assert flags(session_factory, "RISK_CANCELLATION_PATTERN") == []  # four bookings: too few
    fifth = insert_booking(
        session_factory,
        spot,
        user_id,
        day + timedelta(days=9),
        day + timedelta(days=9, hours=3),
        status="CANCELLED",
    )
    cancelled(fifth, by="admin")
    assert flags(session_factory, "RISK_CANCELLATION_PATTERN") == []  # not the driver's doing
    cancelled(fifth)
    (pattern,) = flags(session_factory, "RISK_CANCELLATION_PATTERN")
    assert pattern.details == {"cancelled": 3, "bookings": 5}

    for index in range(5):
        short = insert_booking(
            session_factory,
            spot,
            user_id,
            day + timedelta(days=20 + index),
            day + timedelta(days=20 + index, hours=1),
            status="CANCELLED",
        )
        cancelled(short)
    (suspicious,) = flags(session_factory, "RISK_SUSPICIOUS_BOOKING_PATTERN")
    assert suspicious.details is not None
    assert suspicious.details["reasons"] == ["short_bookings_cancelled"]
    assert suspicious.details["short_cancellations"] == 5


# ---------- scans ----------


def test_RISK_FAILED_QR_SCANS_at_one_scanner(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    key = scanner_key(session_factory, spot)
    for attempt in range(5):
        assert scan(client, key, f"not-a-pass-{attempt}", "ENTRY")["access_granted"] is False
        OutboxDispatcher(session_factory, build_registry()).run_batch()
    (flag,) = flags(session_factory)
    assert (flag.rule_code, flag.subject_type) == ("RISK_FAILED_QR_SCANS", "scanner")
    assert flag.details == {"failed_scans": 5, "window_minutes": 10}


def test_RISK_QR_REPLAY_then_the_driver_is_suspended_from_the_queue_RISK_F3_F4(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    admin_id: uuid.UUID,
    admin: dict[str, str],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    driver = bearer(settings, user_id)
    key = scanner_key(session_factory, spot)
    start = clock.now() + timedelta(hours=1)
    booking, _ = paid_booking(client, driver, spot, start, start + timedelta(hours=2))
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    token = qr_token(client, driver, booking["id"])
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"] is True
    clock.advance(timedelta(minutes=2))
    again = scan(client, key, token, "ENTRY")
    assert (again["access_granted"], again["reason"]) == (False, "ALREADY_CHECKED_IN")
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    (flag,) = flags(session_factory, "RISK_QR_REPLAY")
    assert (flag.subject_type, str(flag.subject_id)) == ("booking", booking["id"])
    assert flag.details is not None
    assert (flag.details["why"], flag.details["user_id"]) == ("already_inside", str(user_id))
    assert user_status(session_factory, user_id) == "ACTIVE"  # RISK-R1

    driver = bearer(settings, user_id)  # the clock moved past the first token's expiry
    queue = client.get(f"{API}/admin/risk/flags", headers=admin)
    assert queue.status_code == 200
    assert [item["id"] for item in queue.json()["items"]] == [str(flag.id)]
    assert client.get(f"{API}/admin/risk/flags", headers=driver).status_code == 403
    assert review(client, driver, flag.id, action="dismiss", note="ok").status_code == 403
    assert review(client, admin, flag.id, action="suspend_subject", note="").status_code == 422
    assert review(client, admin, flag.id, action="ban", note="Not allowed").status_code == 422

    acted = review(client, admin, flag.id, action="suspend_subject", note="Pass shared twice.")
    assert acted.status_code == 200, acted.text
    body = acted.json()
    assert (body["status"], body["reviewed_by"], body["review_note"]) == (
        "ACTIONED",
        str(admin_id),
        "Pass shared twice.",
    )
    assert user_status(session_factory, user_id) == "SUSPENDED"
    with session_factory() as session:
        actions = session.scalars(
            select(AuditLog.action).where(AuditLog.actor_id == admin_id).order_by(AuditLog.id)
        ).all()
    assert actions == ["risk.suspend_subject", "user.suspended"]
    twice = review(client, admin, flag.id, action="confirm", note="Again.")
    assert twice.status_code == 409
    assert review(client, admin, uuid.uuid4(), action="confirm", note="None.").status_code == 404
    assert client.get(f"{API}/admin/risk/flags", headers=admin).json()["items"] == []
    actioned = client.get(
        f"{API}/admin/risk/flags",
        headers=admin,
        params={"status": "ACTIONED", "rule": "RISK_QR_REPLAY"},
    ).json()
    assert [item["id"] for item in actioned["items"]] == [str(flag.id)]


# ---------- hosts and accounts ----------


def test_RISK_HOST_LISTING_ABUSE_duplicates_and_rejections_then_the_host_is_suspended(
    client: TestClient,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    copier = insert_host(session_factory)
    copy = insert_listing(session_factory, copier, 19.2, 72.9, title="  bandra   BASEMENT ")
    emit(session_factory, "listing.created", {"listing_id": str(copy), "host_id": str(copier)})
    (flag,) = flags(session_factory)
    assert (flag.rule_code, flag.subject_id) == ("RISK_HOST_LISTING_ABUSE", copier)
    assert flag.details is not None
    assert flag.details["similar"] == [
        {"listing_id": str(spot), "host_id": str(host_id), "why": "title"}
    ]
    nearby = insert_listing(session_factory, copier, LAT + 0.00005, LNG, title="Other name")
    emit(
        session_factory,
        "listing.updated",
        {"listing_id": str(nearby), "host_id": str(copier), "fields": ["images"]},
    )
    assert flags(session_factory)[0].hits == 1  # photos cannot make a duplicate
    emit(
        session_factory,
        "listing.updated",
        {"listing_id": str(nearby), "host_id": str(copier), "fields": ["latitude"]},
    )
    (flag,) = flags(session_factory)
    assert flag.hits == 2
    assert flag.details is not None
    assert flag.details["similar"][0]["why"] == "location"

    suspended = review(client, admin, flag.id, action="suspend_subject", note="Copied listings.")
    assert suspended.status_code == 200, suspended.text
    with session_factory() as session:
        host = session.get(Host, copier)
        assert host is not None
        assert host.verification_status == "SUSPENDED"

    with session_factory() as session:
        for listing in session.scalars(select(ParkingSpot).where(ParkingSpot.host_id == host_id)):
            listing.verification_status = "REJECTED"
        session.commit()
    for _ in range(2):
        extra = insert_listing(session_factory, host_id, 18.5, 73.8, title=f"Spot {uuid.uuid4()}")
        with session_factory() as session:
            listing = session.get(ParkingSpot, extra)
            assert listing is not None
            listing.verification_status = "REJECTED"
            session.commit()
    emit(
        session_factory,
        "listing.moderated",
        {"listing_id": str(spot), "host_id": str(host_id), "action": "verify"},
    )
    assert len(flags(session_factory)) == 1  # approvals are not looked at
    emit(
        session_factory,
        "listing.moderated",
        {"listing_id": str(spot), "host_id": str(host_id), "action": "reject"},
    )
    rejected = [f for f in flags(session_factory) if f.subject_id == host_id]
    assert len(rejected) == 1
    assert rejected[0].details is not None
    assert rejected[0].details["reasons"] == ["rejected_listings"]


def test_six_listings_in_a_day_flag_the_host(
    session_factory: sessionmaker[Session], host_id: uuid.UUID, frozen_clock: datetime
) -> None:
    for index in range(6):
        listing = insert_listing(
            session_factory, host_id, 18 + index, 73, title=f"Lot number {index}"
        )
        emit(
            session_factory,
            "listing.created",
            {"listing_id": str(listing), "host_id": str(host_id)},
        )
    (flag,) = flags(session_factory)
    assert flag.details is not None
    assert (flag.details["reasons"], flag.details["listings_last_day"]) == (["many_listings"], 6)


def test_refresh_token_reuse_is_flagged_and_can_be_confirmed(
    client: TestClient,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    emit(
        session_factory,
        "identity.refresh_token_reused",
        {"user_id": str(user_id), "token_id": str(uuid.uuid4())},
    )
    (flag,) = flags(session_factory)
    assert (flag.rule_code, flag.score) == ("RISK_REFRESH_TOKEN_REUSE", 90)
    confirmed = review(client, admin, flag.id, action="confirm", note="User told to log in again.")
    assert confirmed.json()["status"] == "REVIEWED"
    assert user_status(session_factory, user_id) == "ACTIVE"


def test_a_scanner_flag_cannot_suspend_anyone(
    client: TestClient,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    key = scanner_key(session_factory, spot)
    for attempt in range(5):
        scan(client, key, f"bad-{attempt}", "ENTRY")
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    (flag,) = flags(session_factory)
    refused = review(client, admin, flag.id, action="suspend_subject", note="Lock it.")
    assert refused.status_code == 409
    assert flags(session_factory)[0].status == "OPEN"  # nothing changed


def test_old_signals_are_deleted(
    session_factory: sessionmaker[Session], user_id: uuid.UUID, frozen_clock: datetime
) -> None:
    failed_payment(session_factory, user_id)
    clock.advance(timedelta(days=2, minutes=1))
    failed_payment(session_factory, user_id)
    with session_factory() as session:
        assert risk_service.purge_signals(session) == 1
        session.commit()
        assert len(session.scalars(select(RiskSignal)).all()) == 1


def test_a_flag_is_raised_and_added_to_when_postgres_plans_generically_RISK_R2_D78(
    database_url: str,
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    """Found by the Gate 8b load test: on a long-lived connection the upsert is planned
    generically, and its partial index condition must still match."""
    with generic_plan_sessions(database_url) as sessions, sessions() as session:
        for _ in range(3):
            risk_service._flag(session, rules.PAYMENT_FAILURES, "user", user_id, rules.Hit(10))
        session.commit()
    (flag,) = flags(session_factory, rules.PAYMENT_FAILURES)
    assert (flag.status, flag.hits) == ("OPEN", 3)
