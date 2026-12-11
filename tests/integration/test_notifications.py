"""Notifications (spec 8.13: NOTIF-R1, the driver and host notifications, the in-app API)
against real PostgreSQL: created from outbox events and the two scheduled jobs, never twice;
email/SMS for the key events only; sent by the worker with retries and backoff, then FAILED;
read and marked by their owner only. Nothing about a message's address or text is logged."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher
from app.modules.identity.models import User
from app.modules.notification import service as notification_service
from app.modules.notification.channels import Channels, LogPushSender
from app.modules.notification.models import Notification
from app.worker import build_registry
from tests.conftest import RecordingMessenger
from tests.factories import (
    bearer,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    live_listing,
    moderate,
    paid_booking,
    review,
    submitted_host,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295
BASE = "https://parkease.test"


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, name="Asha")


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def host_user(session_factory: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    """(host id, the host's user id)."""
    from app.modules.host.models import Host

    host_id = insert_host(session_factory)
    with session_factory() as session:
        host = session.get(Host, host_id)
        assert host is not None
        return host_id, host.user_id


@pytest.fixture
def spot(
    session_factory: sessionmaker[Session], host_user: tuple[uuid.UUID, uuid.UUID]
) -> uuid.UUID:
    return insert_listing(session_factory, host_user[0], LAT, LNG, title="Bandra basement")


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def send(session_factory: sessionmaker[Session], messenger: RecordingMessenger) -> int:
    channels = Channels(messenger=messenger, push=LogPushSender(), public_base_url=BASE)
    with session_factory() as session:
        return notification_service.send_due(session, channels)


def rows(session_factory: sessionmaker[Session], user_id: uuid.UUID | None = None) -> list[Any]:
    with session_factory() as session:
        statement = select(Notification).order_by(Notification.created_at, Notification.id)
        if user_id is not None:
            statement = statement.where(Notification.user_id == user_id)
        return list(session.scalars(statement))


def kinds(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> set[tuple[str, str]]:
    return {(row.type, row.channel) for row in rows(session_factory, user_id)}


def paid(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    *,
    starts_in: timedelta = timedelta(hours=3),
) -> str:
    start = clock.now() + starts_in
    booking, _ = paid_booking(client, driver, spot, start, start + timedelta(hours=2))
    run_outbox(session_factory)
    return str(booking["id"])


# ---------- created from events, once (NOTIF-R1) ----------


def test_a_paid_booking_tells_the_driver_and_the_host_once_NOTIF_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    host_user: tuple[uuid.UUID, uuid.UUID],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id = paid(client, session_factory, driver, spot)
    assert kinds(session_factory, driver_id) == {
        ("booking_confirmed", "IN_APP"),
        ("booking_confirmed", "EMAIL"),
    }
    assert kinds(session_factory, host_user[1]) == {
        ("host_new_booking", "IN_APP"),
        ("host_new_booking", "EMAIL"),
    }
    email, in_app = sorted(rows(session_factory, driver_id), key=lambda row: row.channel)
    assert (in_app.status, in_app.sent_at) == ("SENT", clock.now())  # stored = delivered
    assert (email.status, email.attempts, email.next_attempt_at) == ("QUEUED", 0, clock.now())
    assert email.dedupe_key == f"booking_confirmed:{booking_id}:{driver_id}:EMAIL"
    assert email.payload == {
        "booking_id": booking_id,
        "listing_id": str(spot),
        "listing_title": "Bandra basement",
        "start": (clock.now() + timedelta(hours=3)).isoformat(),
        "end": (clock.now() + timedelta(hours=5)).isoformat(),
        "amount_paise": 10_000,
    }
    # The event again, and the handler run once more: nothing new.
    with session_factory() as session:
        notification_service.booking_confirmed(session, uuid.UUID(booking_id))
        session.commit()
    assert len(rows(session_factory)) == 4


def test_cancelling_a_confirmed_booking_tells_both_and_an_unpaid_hold_tells_nobody(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    host_user: tuple[uuid.UUID, uuid.UUID],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id = paid(client, session_factory, driver, spot, starts_in=timedelta(days=2))
    cancelled = client.post(f"{API}/bookings/{booking_id}/cancel", headers=driver, json={})
    assert cancelled.status_code == 200, cancelled.text
    run_outbox(session_factory)
    assert {("booking_cancelled", "IN_APP"), ("booking_cancelled", "EMAIL")} <= kinds(
        session_factory, driver_id
    )
    assert {("host_booking_cancelled", "IN_APP"), ("host_booking_cancelled", "EMAIL")} <= kinds(
        session_factory, host_user[1]
    )
    (notice,) = [
        row
        for row in rows(session_factory, driver_id)
        if row.type == "booking_cancelled" and row.channel == "IN_APP"
    ]
    assert (notice.payload["refund_paise"], notice.payload["by"]) == (10_000, "driver")

    before = len(rows(session_factory))
    hold = insert_booking(
        session_factory,
        spot,
        driver_id,
        clock.now() + timedelta(days=3),
        clock.now() + timedelta(days=3, hours=1),
        status="PENDING",
        reserved_until=clock.now() + timedelta(minutes=10),
    )
    assert client.post(f"{API}/bookings/{hold}/cancel", headers=driver, json={}).status_code == 200
    run_outbox(session_factory)
    assert len(rows(session_factory)) == before


def test_entry_completion_refund_and_failed_payment_are_in_app_only(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id = insert_booking(
        session_factory, spot, driver_id, clock.now(), clock.now() + timedelta(hours=1)
    )
    payment_id = uuid.uuid4()
    with session_factory() as session:
        notification_service.about_booking(session, booking_id, "entry_recorded")
        notification_service.about_booking(
            session, booking_id, "booking_completed", late_fee_paise=0
        )
        notification_service.about_booking(
            session, booking_id, "refund_paid", subject_id=payment_id, amount_paise=500
        )
        notification_service.about_booking(
            session, booking_id, "payment_failed", subject_id=uuid.uuid4()
        )
        session.commit()
    assert kinds(session_factory, driver_id) == {
        ("entry_recorded", "IN_APP"),
        ("booking_completed", "IN_APP"),
        ("refund_paid", "IN_APP"),
        ("payment_failed", "IN_APP"),
    }


def test_host_reviews_and_listing_reviews_tell_the_host(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    rejected_user, _, rejected_host = submitted_host(client, settings, session_factory)
    review(client, admin, rejected_host, "start_review")
    review(client, admin, rejected_host, "reject", reason="The document is unreadable")
    _, _, listing = live_listing(client, settings, session_factory, admin)
    moderate(client, admin, listing["id"], "suspend", reason="Reported as unsafe")
    run_outbox(session_factory)

    (rejection,) = [row for row in rows(session_factory, rejected_user) if row.channel == "IN_APP"]
    assert (rejection.type, rejection.payload["result"]) == ("host_verification", "REJECTED")
    assert ("host_verification", "EMAIL") in kinds(session_factory, rejected_user)
    verified_user = next(
        row.user_id
        for row in rows(session_factory)
        if row.type == "host_verification" and row.payload["result"] == "VERIFIED"
    )
    listing_notices = [
        row.payload["action"]
        for row in rows(session_factory, verified_user)
        if row.type == "listing_moderated"
    ]
    assert sorted(listing_notices) == ["suspend", "verify"]
    assert ("listing_moderated", "EMAIL") not in kinds(session_factory, verified_user)


def test_a_phone_only_account_gets_sms_and_a_closed_account_only_in_app(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    messenger: RecordingMessenger,
    frozen_clock: datetime,
) -> None:
    phone_user = create_user(session_factory, email=None, phone="+919876543210")
    closed_user = create_user(session_factory, status="DEACTIVATED")
    for days, user_id in enumerate((phone_user, closed_user), start=1):
        booking_id = insert_booking(
            session_factory,
            spot,
            user_id,
            clock.now() + timedelta(days=days),
            clock.now() + timedelta(days=days, hours=1),
        )
        with session_factory() as session:
            notification_service.booking_confirmed(session, booking_id)
            session.commit()
    assert ("booking_confirmed", "SMS") in kinds(session_factory, phone_user)
    assert kinds(session_factory, closed_user) == {("booking_confirmed", "IN_APP")}
    messenger.messages.clear()
    assert send(session_factory, messenger) >= 1
    sms = [message for message in messenger.messages if message.to == "+919876543210"]
    assert len(sms) == 1
    assert sms[0].channel == "SMS"
    assert sms[0].body.startswith("ParkEase: Bandra basement, ")


# ---------- sending (NOTIF-R1) ----------


def sent_emails() -> float:
    value = REGISTRY.get_sample_value(
        "parkease_notifications_total", {"channel": "EMAIL", "outcome": "sent"}
    )
    return value or 0.0


def test_the_worker_sends_queued_email_once(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    messenger: RecordingMessenger,
    frozen_clock: datetime,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paid(client, session_factory, driver, spot)
    messenger.messages.clear()
    capsys.readouterr()
    sent_before = sent_emails()
    assert send(session_factory, messenger) == 2  # the driver's and the host's
    assert send(session_factory, messenger) == 0  # nothing twice
    assert sent_emails() == sent_before + 2  # parkease_notifications_total
    with session_factory() as session:
        address = session.get(User, driver_id).email  # type: ignore[union-attr]
    (mine,) = [message for message in messenger.messages if message.to == address]
    assert mine.channel == "EMAIL"
    assert mine.subject == "ParkEase: Booking confirmed"
    assert mine.body.startswith("Hello Asha,\n\nBandra basement, ")
    assert "We received ₹100. Your entry pass is ready in My bookings." in mine.body
    assert f"Open ParkEase: {BASE}/bookings.html" in mine.body
    assert "token" not in mine.body.lower()
    email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
    assert (email.status, email.attempts, email.sent_at, email.last_error) == (
        "SENT",
        1,
        clock.now(),
        None,
    )
    logs = capsys.readouterr().out
    assert address is not None and address not in logs  # never the address
    assert "Bandra basement" not in logs  # never the text


def test_failed_sends_back_off_then_fail_after_five_attempts_NOTIF_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    messenger: RecordingMessenger,
    frozen_clock: datetime,
) -> None:
    paid(client, session_factory, driver, spot)
    messenger.fail = True
    gaps = []
    for attempt in range(1, 6):
        assert send(session_factory, messenger) == 0
        email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
        assert (email.attempts, email.last_error) == (attempt, "PROVIDER_UNAVAILABLE")
        if attempt < 5:
            assert email.status == "QUEUED"
            gaps.append(email.next_attempt_at - clock.now())
            assert send(session_factory, messenger) == 0  # not due yet
            clock.freeze(email.next_attempt_at)
    assert gaps == [timedelta(seconds=seconds) for seconds in (30, 60, 120, 240)]
    assert email.status == "FAILED"
    messenger.fail = False
    clock.freeze(clock.now() + timedelta(hours=1))
    send(session_factory, messenger)
    email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
    assert (email.status, email.attempts) == ("FAILED", 5)  # never again


def test_a_send_whose_worker_died_is_retried_then_given_up(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    messenger: RecordingMessenger,
    frozen_clock: datetime,
) -> None:
    booking_id = insert_booking(
        session_factory, spot, driver_id, clock.now(), clock.now() + timedelta(hours=1)
    )
    with session_factory() as session:
        notification_service.about_booking(session, booking_id, "booking_starting_soon")
        session.execute(  # four attempts made, the fifth claimed by a worker that died
            update(Notification)
            .where(Notification.channel == "EMAIL")
            .values(attempts=5, next_attempt_at=clock.now())
        )
        session.commit()
    assert send(session_factory, messenger) == 0
    email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
    assert (email.status, email.last_error) == ("FAILED", "no_answer")
    assert messenger.messages == []


def test_an_account_without_the_address_fails_at_once(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    messenger: RecordingMessenger,
    frozen_clock: datetime,
) -> None:
    booking_id = insert_booking(
        session_factory, spot, driver_id, clock.now(), clock.now() + timedelta(hours=1)
    )
    with session_factory() as session:
        notification_service.about_booking(session, booking_id, "booking_starting_soon")
        session.execute(
            update(User).where(User.id == driver_id).values(email=None, phone="+919812345678")
        )
        session.commit()
    send(session_factory, messenger)
    email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
    assert (email.status, email.last_error, email.attempts) == ("FAILED", "no_address", 1)


def test_the_push_channel_is_a_logging_stub(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    messenger: RecordingMessenger,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with session_factory() as session:
        session.add(
            Notification(
                user_id=driver_id,
                channel="PUSH",
                type="booking_starting_soon",
                payload={"start": "2026-12-10T12:00:00+00:00", "listing_title": "Bandra"},
                dedupe_key="test:push",
                next_attempt_at=clock.now(),
            )
        )
        session.commit()
    capsys.readouterr()
    assert send(session_factory, messenger) == 1
    assert messenger.messages == []
    assert '"event": "push.stub_sent"' in capsys.readouterr().out
    (row,) = rows(session_factory, driver_id)
    assert row.status == "SENT"


# ---------- the scheduled jobs (spec 8.13) ----------


def test_starting_soon_tells_each_driver_once_30_minutes_ahead(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    now = clock.now()

    def booking(starts_in: timedelta, status: str = "CONFIRMED", slot: int = 1) -> uuid.UUID:
        start = now + starts_in
        return insert_booking(
            session_factory,
            spot,
            driver_id,
            start,
            start + timedelta(minutes=30),
            status=status,
            slot_index=slot,
        )

    soon = booking(timedelta(minutes=20))
    booking(timedelta(minutes=31), slot=4)  # not yet
    booking(timedelta(minutes=-1), slot=2)  # already started
    booking(timedelta(minutes=25), status="CANCELLED", slot=3)
    with session_factory() as session:
        assert notification_service.starting_soon(session) == 2  # in-app and email
        session.commit()
    with session_factory() as session:
        assert notification_service.starting_soon(session) == 0  # once
        session.commit()
    notices = [row for row in rows(session_factory, driver_id) if row.channel == "IN_APP"]
    assert [(row.type, row.payload["booking_id"]) for row in notices] == [
        ("booking_starting_soon", str(soon))
    ]


def test_overstay_is_noticed_once_after_each_bookings_own_grace_period(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    now = clock.now()

    def checked_in(ended_ago: timedelta, slot: int, status: str = "CHECKED_IN") -> uuid.UUID:
        end = now - ended_ago
        return insert_booking(
            session_factory,
            spot,
            driver_id,
            end - timedelta(hours=1),
            end,
            status=status,
            slot_index=slot,
        )

    over = checked_in(timedelta(minutes=11), 1)  # grace 10 minutes: over
    within = checked_in(timedelta(minutes=10), 2)  # exactly at the end of grace: not yet
    checked_in(timedelta(hours=2), 3, status="COMPLETED")  # left already
    long_grace = checked_in(timedelta(minutes=20), 4)
    with session_factory() as session:  # this booking was made under a 30-minute grace period
        from app.modules.booking.models import Booking

        row = session.get(Booking, long_grace)
        assert row is not None
        row.pricing_snapshot = {
            **row.pricing_snapshot,
            "penalty_policy": {"grace_minutes": 30, "block_minutes": 15, "fee_per_block_paise": 1},
        }
        session.commit()
    with session_factory() as session:
        notification_service.overstays(session)
        session.commit()
    with session_factory() as session:
        assert notification_service.overstays(session) == 0
        session.commit()
    told = {
        row.payload["booking_id"]
        for row in rows(session_factory, driver_id)
        if row.type == "overstay_detected" and row.channel == "IN_APP"
    }
    assert told == {str(over)}
    assert within and long_grace  # the others are not told yet
    (email,) = [row for row in rows(session_factory, driver_id) if row.channel == "EMAIL"]
    assert (email.type, email.payload["fee_per_block_paise"]) == ("overstay_detected", 5_000)


# ---------- reading and marking (spec 8.13) ----------


def notify(session_factory: sessionmaker[Session], user_id: uuid.UUID, count: int) -> None:
    with session_factory() as session:
        for index in range(count):
            clock.freeze(clock.now() + timedelta(seconds=1))
            notification_service.notify(
                session,
                user_id,
                "booking_completed",
                {"booking_id": str(uuid.uuid4()), "listing_title": f"Space {index}"},
                subject_id=f"test{index}",
            )
        session.commit()


def test_users_list_and_mark_their_own_notifications(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    notify(session_factory, driver_id, 3)
    other_id = create_user(session_factory)
    notify(session_factory, other_id, 1)
    driver = bearer(settings, driver_id)

    assert client.get(f"{API}/notifications").status_code == 401
    page = client.get(f"{API}/notifications", headers=driver, params={"limit": 2}).json()
    assert (page["total"], page["unread_count"], len(page["items"])) == (3, 3, 2)
    newest = page["items"][0]
    assert newest["title"] == "Booking complete"
    assert newest["body"] == "You left Space 2. Thanks for parking with ParkEase."
    assert (newest["link"], newest["read"], newest["read_at"]) == ("/bookings.html", False, None)

    read = client.post(f"{API}/notifications/{newest['id']}/read", headers=driver)
    assert read.status_code == 200 and read.json()["read"] is True
    again = client.post(f"{API}/notifications/{newest['id']}/read", headers=driver)
    assert again.json()["read_at"] == read.json()["read_at"]  # idempotent
    unread = client.get(f"{API}/notifications", headers=driver, params={"unread": True}).json()
    assert (unread["total"], unread["unread_count"]) == (2, 2)
    assert newest["id"] not in [item["id"] for item in unread["items"]]

    (theirs,) = [row for row in rows(session_factory, other_id)]
    assert client.post(f"{API}/notifications/{theirs.id}/read", headers=driver).status_code == 404
    assert (
        client.post(f"{API}/notifications/{uuid.uuid4()}/read", headers=driver).status_code == 404
    )

    marked = client.post(f"{API}/notifications/read-all", headers=driver)
    assert marked.json() == {"marked": 2}
    assert client.get(f"{API}/notifications", headers=driver).json()["unread_count"] == 0
    assert client.post(f"{API}/notifications/read-all", headers=driver).json() == {"marked": 0}
    (theirs,) = [row for row in rows(session_factory, other_id)]
    assert theirs.read_at is None  # someone else's stay unread
    assert {row.status for row in rows(session_factory, driver_id)} == {"READ"}


def test_only_in_app_rows_are_listed(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id = insert_booking(
        session_factory, spot, driver_id, clock.now(), clock.now() + timedelta(hours=1)
    )
    with session_factory() as session:
        notification_service.about_booking(session, booking_id, "booking_starting_soon")
        session.commit()
    assert len(rows(session_factory, driver_id)) == 2  # in-app and email
    page = client.get(f"{API}/notifications", headers=driver).json()
    assert [item["type"] for item in page["items"]] == ["booking_starting_soon"]
    assert page["items"][0]["booking_id"] == str(booking_id)
    email = next(row for row in rows(session_factory, driver_id) if row.channel == "EMAIL")
    assert client.post(f"{API}/notifications/{email.id}/read", headers=driver).status_code == 404
