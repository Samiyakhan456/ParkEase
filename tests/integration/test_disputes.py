"""Disputes (spec 8.15, ADMIN-F7) against real PostgreSQL: the driver of a paid booking or its
listing's host opens one, up to 7 days after the end, one active at a time; while it is open
the host's earnings for the booking are not released; an admin reviews and settles it
(audited), optionally with a refund that the Payment module pays once; both sides are told."""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.auth import Principal, Role
from app.core.config import Settings
from app.core.errors import AppError
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.modules.dispute import service as dispute_service
from app.modules.dispute.schemas import OpenDisputeRequest
from app.modules.host.models import Host
from app.modules.notification.models import Notification
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry, Payment
from app.modules.payment.providers.mock import MockProvider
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
REASON = "The barrier was closed and nobody answered."


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, name="Asha")


@pytest.fixture
def admin_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, roles=("ADMIN",))


@pytest.fixture
def host_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


@pytest.fixture
def host_user_id(session_factory: sessionmaker[Session], host_id: uuid.UUID) -> uuid.UUID:
    with session_factory() as session:
        host = session.get(Host, host_id)
        assert host is not None
        return host.user_id


@pytest.fixture
def spot(session_factory: sessionmaker[Session], host_id: uuid.UUID) -> uuid.UUID:
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement", capacity=3)


@pytest.fixture
def key(session_factory: sessionmaker[Session], spot: uuid.UUID) -> str:
    return scanner_key(session_factory, spot)


@pytest.fixture
def provider(client: TestClient) -> MockProvider:
    app: FastAPI = client.app  # type: ignore[assignment]
    return app.state.payment_provider  # type: ignore[no-any-return]


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


class Paid:
    """A paid booking, with what is needed to scan it."""

    def __init__(self, booking_id: str, token: str, start: datetime, end: datetime) -> None:
        self.id = booking_id
        self.token = token
        self.start = start
        self.end = end


def pay(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
) -> Paid:
    start = clock.now() + timedelta(hours=1)
    end = start + timedelta(hours=2)
    booking, _ = paid_booking(client, bearer(settings, driver_id), spot, start, end)
    run_outbox(session_factory)  # confirmed; the pass is issued; earnings pending
    token = qr_token(client, bearer(settings, driver_id), booking["id"])
    return Paid(str(booking["id"]), token, start, end)


def enter_and_leave(
    client: TestClient, session_factory: sessionmaker[Session], key: str, paid: Paid
) -> None:
    clock.freeze(paid.start)
    assert scan(client, key, paid.token, "ENTRY")["access_granted"] is True
    clock.freeze(paid.end)
    assert scan(client, key, paid.token, "EXIT")["access_granted"] is True
    run_outbox(session_factory)


def open_dispute(
    client: TestClient, headers: dict[str, str], booking_id: str, reason: str = REASON
) -> Any:
    return client.post(
        f"{API}/bookings/{booking_id}/disputes", headers=headers, json={"reason": reason}
    )


def settle(client: TestClient, headers: dict[str, str], dispute_id: str, **body: Any) -> Any:
    return client.patch(f"{API}/admin/disputes/{dispute_id}", headers=headers, json=body)


def released(session_factory: sessionmaker[Session], booking_id: str) -> int:
    with session_factory() as session:
        return int(
            session.scalar(
                select(func.coalesce(func.sum(LedgerEntry.amount_paise), 0)).where(
                    LedgerEntry.booking_id == uuid.UUID(booking_id),
                    LedgerEntry.entry_type == "RELEASE",
                    LedgerEntry.account.like("HOST_AVAILABLE:%"),
                )
            )
            or 0
        )


def refunds(session_factory: sessionmaker[Session], booking_id: str) -> list[Payment]:
    with session_factory() as session:
        return list(
            session.scalars(
                select(Payment).where(
                    Payment.booking_id == uuid.UUID(booking_id), Payment.payment_type == "REFUND"
                )
            )
        )


def kinds(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> set[tuple[str, str]]:
    with session_factory() as session:
        rows = session.execute(
            select(Notification.type, Notification.channel).where(
                Notification.user_id == user_id, Notification.type.like("dispute_%")
            )
        ).all()
    return {(row.type, row.channel) for row in rows}


# ---------- held earnings, settlement, refund ----------


def test_an_open_dispute_holds_the_hosts_earnings_until_it_is_resolved_with_a_refund(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    paid = pay(client, settings, session_factory, driver_id, spot)
    opened = open_dispute(client, bearer(settings, driver_id), paid.id)
    assert opened.status_code == 201, opened.text
    dispute = opened.json()
    assert (dispute["status"], dispute["opened_as"], dispute["refund_paise"]) == (
        "OPEN",
        "DRIVER",
        0,
    )
    run_outbox(session_factory)
    assert kinds(session_factory, driver_id) == {("dispute_opened", "IN_APP")}
    assert kinds(session_factory, host_user_id) == {("dispute_opened", "IN_APP")}

    enter_and_leave(client, session_factory, key, paid)
    assert released(session_factory, paid.id) == 0  # held while the dispute is open

    admin = bearer(settings, admin_id)
    reviewing = settle(client, admin, dispute["id"], status="UNDER_REVIEW")
    assert reviewing.json()["status"] == "UNDER_REVIEW"
    run_outbox(session_factory)
    assert released(session_factory, paid.id) == 0  # still held under review

    done = settle(
        client,
        admin,
        dispute["id"],
        status="RESOLVED",
        resolution="Refunding half.",
        refund_paise=5_000,
    )
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["status"], body["refund_paise"], body["resolution"]) == (
        "RESOLVED",
        5_000,
        "Refunding half.",
    )
    assert body["resolved_by"] == str(admin_id)
    run_outbox(session_factory)
    (refund,) = refunds(session_factory, paid.id)
    assert (refund.amount_paise, refund.idempotency_key, refund.reason) == (
        5_000,
        f"refund:dispute:{dispute['id']}",
        "dispute_resolved",
    )
    assert released(session_factory, paid.id) > 0  # released once settled
    with session_factory() as session:
        payment_service.process_refunds(session, provider)
    (refund,) = refunds(session_factory, paid.id)
    assert refund.status == "REFUNDED"
    with session_factory() as session:
        # The ledger always sums to captured - refunded (ledger.py), and nothing is left pending.
        captured = session.scalar(
            select(Payment.amount_paise).where(
                Payment.booking_id == uuid.UUID(paid.id), Payment.payment_type == "BOOKING"
            )
        )
        assert session.scalar(select(func.sum(LedgerEntry.amount_paise))) == captured - 5_000
        pending = session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount_paise), 0)).where(
                LedgerEntry.account.like("HOST_PENDING:%")
            )
        )
        assert pending == 0
    run_outbox(session_factory)
    expected = {
        ("dispute_opened", "IN_APP"),
        ("dispute_resolved", "IN_APP"),
        ("dispute_resolved", "EMAIL"),
    }
    assert kinds(session_factory, driver_id) == expected
    assert kinds(session_factory, host_user_id) == expected

    # The settlement event delivered again pays nothing twice.
    with session_factory() as session:
        event = session.scalars(
            select(OutboxEvent).where(OutboxEvent.topic == "dispute.resolved")
        ).one()
        event.status = "PENDING"
        session.commit()
    run_outbox(session_factory)
    assert len(refunds(session_factory, paid.id)) == 1


def test_a_rejected_dispute_releases_the_earnings_without_a_refund(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    paid = pay(client, settings, session_factory, driver_id, spot)
    enter_and_leave(client, session_factory, key, paid)
    pending_release = released(session_factory, paid.id)
    assert pending_release > 0  # no dispute yet: released at completion
    opened = open_dispute(
        client, bearer(settings, host_user_id), paid.id, "The driver parked across two bays."
    )
    assert opened.json()["opened_as"] == "HOST"
    rejected = settle(
        client,
        bearer(settings, admin_id),
        opened.json()["id"],
        status="REJECTED",
        resolution="No evidence.",
    )
    assert rejected.json()["status"] == "REJECTED"
    run_outbox(session_factory)
    assert refunds(session_factory, paid.id) == []
    assert released(session_factory, paid.id) == pending_release  # never released twice
    assert ("dispute_resolved", "EMAIL") in kinds(session_factory, driver_id)


# ---------- who may open one, and when ----------


def test_only_the_driver_or_the_host_may_dispute_a_booking(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
) -> None:
    start = datetime(2026, 12, 20, 10, tzinfo=UTC)
    booking_id = insert_booking(session_factory, spot, driver_id, start, start + timedelta(hours=2))
    stranger = bearer(settings, create_user(session_factory))
    assert open_dispute(client, stranger, str(booking_id)).status_code == 404
    assert open_dispute(client, bearer(settings, admin_id), str(booking_id)).status_code == 404
    assert open_dispute(client, bearer(settings, driver_id), str(uuid.uuid4())).status_code == 404
    response = client.post(f"{API}/bookings/{booking_id}/disputes", json={"reason": REASON})
    assert response.status_code == 401
    short = open_dispute(client, bearer(settings, driver_id), str(booking_id), "Bad.")
    assert short.status_code == 422

    first = open_dispute(client, bearer(settings, host_user_id), str(booking_id))
    assert first.status_code == 201
    again = open_dispute(client, bearer(settings, driver_id), str(booking_id))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "DISPUTE_ALREADY_OPEN"

    mine = client.get(f"{API}/disputes/mine", headers=bearer(settings, driver_id)).json()["items"]
    assert [item["id"] for item in mine] == [first.json()["id"]]
    theirs = client.get(f"{API}/disputes/mine", headers=bearer(settings, host_user_id)).json()
    assert [item["id"] for item in theirs["items"]] == [first.json()["id"]]
    assert client.get(f"{API}/disputes/mine", headers=stranger).json()["items"] == []
    one = f"{API}/disputes/{first.json()['id']}"
    assert client.get(one, headers=bearer(settings, driver_id)).status_code == 200
    assert client.get(one, headers=bearer(settings, admin_id)).status_code == 200
    assert client.get(one, headers=stranger).status_code == 404

    settle(
        client,
        bearer(settings, admin_id),
        first.json()["id"],
        status="REJECTED",
        resolution="Nothing to do.",
    )
    later = open_dispute(client, bearer(settings, driver_id), str(booking_id))
    assert later.status_code == 201  # a new one once the first is settled


@pytest.mark.parametrize("status", ["PENDING", "EXPIRED", "FAILED"])
def test_an_unpaid_booking_cannot_be_disputed(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    status: str,
) -> None:
    start = datetime(2026, 12, 20, 10, tzinfo=UTC)
    booking_id = insert_booking(
        session_factory, spot, driver_id, start, start + timedelta(hours=2), status=status
    )
    response = open_dispute(client, bearer(settings, driver_id), str(booking_id))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"


def test_disputes_close_seven_days_after_the_booking_ends(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    end = frozen_clock - timedelta(days=7)
    booking_id = insert_booking(
        session_factory, spot, driver_id, end - timedelta(hours=2), end, status="COMPLETED"
    )
    assert open_dispute(client, bearer(settings, driver_id), str(booking_id)).status_code == 201
    late = insert_booking(
        session_factory,
        spot,
        driver_id,
        end - timedelta(hours=5),
        end - timedelta(seconds=1),
        status="COMPLETED",
        slot_index=2,
    )
    closed = open_dispute(client, bearer(settings, driver_id), str(late))
    assert closed.status_code == 409
    assert closed.json()["error"]["details"]["reason"] == "window_closed"


def test_two_racing_disputes_of_one_booking_make_one(
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
) -> None:
    start = datetime(2026, 12, 20, 10, tzinfo=UTC)
    booking_id = insert_booking(session_factory, spot, driver_id, start, start + timedelta(hours=2))
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def open_it(user_id: uuid.UUID) -> None:
        principal = Principal(user_id=user_id, roles=frozenset({Role.DRIVER, Role.HOST}))
        with session_factory() as session:
            barrier.wait()
            try:
                dispute_service.open_dispute(
                    session, principal, booking_id, OpenDisputeRequest(reason=REASON)
                )
                outcomes.append("opened")
            except AppError as error:
                outcomes.append(error.code)

    threads = [threading.Thread(target=open_it, args=(user,)) for user in (driver_id, host_user_id)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(outcomes) == ["DISPUTE_ALREADY_OPEN", "opened"]


# ---------- the admin side ----------


def test_admins_review_and_settle_disputes_audited_ADMIN_F7_ADMIN_R1(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin_id: uuid.UUID,
    spot: uuid.UUID,
) -> None:
    start = datetime(2026, 12, 20, 10, tzinfo=UTC)
    booking_id = insert_booking(
        session_factory, spot, driver_id, start, start + timedelta(hours=2), amount_paise=10_000
    )
    dispute_id = open_dispute(client, bearer(settings, driver_id), str(booking_id)).json()["id"]
    admin = bearer(settings, admin_id)
    driver = bearer(settings, driver_id)

    queue = client.get(f"{API}/admin/disputes", headers=admin).json()
    assert [item["id"] for item in queue["items"]] == [dispute_id]
    item = queue["items"][0]
    assert (item["booking_status"], item["booking_amount_paise"], item["listing_id"]) == (
        "CONFIRMED",
        10_000,
        str(spot),
    )
    assert client.get(f"{API}/admin/disputes", headers=driver).status_code == 403
    assert settle(client, driver, dispute_id, status="UNDER_REVIEW").status_code == 403

    for body in (
        {"status": "RESOLVED"},  # no resolution
        {"status": "REJECTED", "resolution": "No.", "refund_paise": 100},  # refund needs RESOLVED
        {"status": "OPEN"},
        {"status": "RESOLVED", "resolution": "ok", "extra": 1},
    ):
        assert settle(client, admin, dispute_id, **body).status_code == 422, body
    too_much = settle(
        client, admin, dispute_id, status="RESOLVED", resolution="Refund.", refund_paise=10_001
    )
    assert too_much.status_code == 422

    assert settle(client, admin, dispute_id, status="UNDER_REVIEW").status_code == 200
    back = settle(client, admin, dispute_id, status="UNDER_REVIEW")
    assert back.status_code == 409
    assert back.json()["error"]["code"] == "INVALID_TRANSITION"
    assert (
        settle(
            client,
            admin,
            dispute_id,
            status="RESOLVED",
            resolution="Refunded in full.",
            refund_paise=10_000,
        ).status_code
        == 200
    )
    reopened = settle(client, admin, dispute_id, status="REJECTED", resolution="Changed my mind.")
    assert reopened.status_code == 409
    assert client.get(f"{API}/admin/disputes", headers=admin).json()["items"] == []
    every = client.get(f"{API}/admin/disputes", headers=admin, params={"status": "ALL"}).json()
    assert [item["status"] for item in every["items"]] == ["RESOLVED"]
    assert client.get(f"{API}/admin/disputes/{uuid.uuid4()}", headers=admin).status_code == 404

    with session_factory() as session:
        audits = session.execute(
            select(AuditLog.action, AuditLog.actor_id, AuditLog.before, AuditLog.after)
            .where(AuditLog.entity_type == "dispute")
            .order_by(AuditLog.id)
        ).all()
    assert [(action, before["status"], after["status"]) for action, _, before, after in audits] == [
        ("dispute.under_review", "OPEN", "UNDER_REVIEW"),
        ("dispute.resolved", "UNDER_REVIEW", "RESOLVED"),
    ]
    assert {actor for _, actor, _, _ in audits} == {admin_id}
    assert audits[1][3]["refund_paise"] == 10_000


def test_a_second_dispute_is_refused_when_postgres_plans_generically_D78(
    database_url: str,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
) -> None:
    """Found by the Gate 8b load test: the partial-index upsert must match on a long-lived
    connection's generic plan too."""
    start = datetime(2026, 12, 20, 10, tzinfo=UTC)
    booking_id = insert_booking(session_factory, spot, driver_id, start, start + timedelta(hours=2))
    request = OpenDisputeRequest(reason=REASON)
    with generic_plan_sessions(database_url) as sessions:
        with sessions() as session:
            host = Principal(user_id=host_user_id, roles=frozenset({Role.HOST}))
            dispute_service.open_dispute(session, host, booking_id, request)
        with sessions() as session, pytest.raises(AppError) as refused:
            driver = Principal(user_id=driver_id, roles=frozenset({Role.DRIVER}))
            dispute_service.open_dispute(session, driver, booking_id, request)
    assert refused.value.code == "DISPUTE_ALREADY_OPEN"
