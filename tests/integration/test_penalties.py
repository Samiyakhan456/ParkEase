"""Late fees (spec 8.10, 11.5: PEN-F4..F7, PEN-R2..R7) against real PostgreSQL: a driver who
leaves late owes one fee, charged after the exit by the worker, split between host and
platform; a failed charge never touches the exit or the completed booking and is retried with
backoff, then left for an admin to retry or waive (audited)."""

import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.core.platform_config import PlatformConfigEntry
from app.modules.access.models import EntryLog
from app.modules.booking.models import Booking
from app.modules.notification.models import Notification
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry, Payment, PaymentEvent
from app.modules.payment.providers.base import ProviderCharge, ProviderError
from app.modules.payment.providers.mock import MockProvider
from app.worker import build_registry
from tests.factories import (
    bearer,
    create_user,
    insert_host,
    insert_listing,
    paid_booking,
    qr_token,
    scan,
    scanner_key,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295
FEE_TWO_BLOCKS = 10_000  # 26 minutes late: grace 10, then two 15-minute blocks of Rs 50
TOKENS: dict[str, str] = {}


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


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
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement")


@pytest.fixture
def key(session_factory: sessionmaker[Session], spot: uuid.UUID) -> str:
    return scanner_key(session_factory, spot)


@pytest.fixture
def provider(client: TestClient) -> MockProvider:
    app: FastAPI = client.app  # type: ignore[assignment]
    return app.state.payment_provider  # type: ignore[no-any-return]


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def collect(session_factory: sessionmaker[Session], provider: Any) -> int:
    with session_factory() as session:
        return payment_service.collect_penalties(session, provider)


def penalties(session_factory: sessionmaker[Session]) -> list[Payment]:
    with session_factory() as session:
        return list(
            session.scalars(
                select(Payment).where(Payment.payment_type == "PENALTY").order_by(Payment.id)
            )
        )


def the_penalty(session_factory: sessionmaker[Session]) -> Payment:
    (penalty,) = penalties(session_factory)
    return penalty


def kinds(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> list[tuple[str, str]]:
    with session_factory() as session:
        rows = session.execute(
            select(Notification.type, Notification.channel)
            .where(Notification.user_id == user_id)
            .order_by(Notification.type, Notification.channel)
        ).all()
    return [(row.type, row.channel) for row in rows]


def leave(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    *,
    late: timedelta,
) -> str:
    """Book and pay, enter at the start, leave `late` after the end; the outbox has run.
    Returns the booking id (the pass's token is kept in TOKENS)."""
    start = clock.now() + timedelta(hours=1)
    end = start + timedelta(hours=2)
    booking, _ = paid_booking(client, driver, spot, start, end)
    run_outbox(session_factory)  # the pass is issued
    token = qr_token(client, driver, booking["id"])
    TOKENS[str(booking["id"])] = token
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"] is True
    clock.freeze(end + late)
    left = scan(client, key, token, "EXIT")
    assert left["access_granted"] is True  # PEN-R7: the exit never waits for the fee
    run_outbox(session_factory)  # earnings released, the fee opened, the driver told
    return str(booking["id"])


def penalty_balances(session_factory: sessionmaker[Session], payment_id: uuid.UUID) -> list[Any]:
    with session_factory() as session:
        return [
            (row.account.split(":")[0], row.entry_type, row.amount_paise)
            for row in session.execute(
                select(LedgerEntry).where(LedgerEntry.payment_id == payment_id)
            ).scalars()
        ]


# ---------- opening the fee ----------


def test_leaving_on_time_owes_nothing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=10))  # in grace
    assert penalties(session_factory) == []


def test_a_late_exit_opens_one_fee_and_the_worker_collects_it_PEN_F4_F5_F6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    booking_id = leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.amount_paise, penalty.idempotency_key) == (
        "CREATED",
        FEE_TWO_BLOCKS,
        f"penalty:{booking_id}",
    )
    assert penalty.user_id == driver_id and penalty.next_retry_at == clock.now()  # due at once
    # The driver is told at once that a fee applies (in-app only).
    assert ("booking_completed", "IN_APP") in kinds(session_factory, driver_id)

    assert collect(session_factory, provider) == 1
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.retry_count, penalty.next_retry_at) == ("CAPTURED", 1, None)
    assert penalty.provider_transaction_id is not None
    # PEN-F5: split 80/20 between the host and the platform, as the booking's snapshot says.
    assert sorted(penalty_balances(session_factory, penalty.id)) == [
        ("HOST_AVAILABLE", "PENALTY", 8_000),
        ("PLATFORM_PENALTY", "PENALTY", 2_000),
    ]
    with session_factory() as session:
        events = list(
            session.scalars(
                select(PaymentEvent.event_type)
                .where(PaymentEvent.payment_id == penalty.id)
                .order_by(PaymentEvent.id)
            )
        )
    assert events == ["penalty_opened", "penalty_attempt", "penalty_captured"]
    assert collect(session_factory, provider) == 0  # nothing left to do

    run_outbox(session_factory)  # PEN-F6: the driver is told, in the app and by email
    assert {("penalty_charged", "IN_APP"), ("penalty_charged", "EMAIL")} <= set(
        kinds(session_factory, driver_id)
    )
    seen = client.get(f"{API}/payments", headers=driver, params={"payment_type": "PENALTY"})
    (item,) = seen.json()["items"]
    assert (item["collection_status"], item["amount_paise"], item["booking_id"]) == (
        "COLLECTED",
        FEE_TWO_BLOCKS,
        booking_id,
    )


def test_duplicate_exits_and_replayed_events_create_one_fee_PEN_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    booking_id = leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    again = scan(client, key, TOKENS[booking_id], "EXIT")
    assert again["access_granted"] is False  # ALREADY_LEFT; no second completion
    # The completion event delivered again, and the handler run by two workers at once.
    with session_factory() as session:
        event = session.scalars(
            select(OutboxEvent).where(OutboxEvent.topic == "booking.completed")
        ).one()
        event.status = "PENDING"
        session.commit()
    run_outbox(session_factory)
    barrier = threading.Barrier(2)

    def open_it() -> None:
        with session_factory() as session:
            barrier.wait()
            payment_service.open_penalty(session, uuid.UUID(booking_id), FEE_TWO_BLOCKS)
            session.commit()

    threads = [threading.Thread(target=open_it) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(penalties(session_factory)) == 1
    with session_factory() as session:
        opened = session.scalar(
            select(func.count())
            .select_from(PaymentEvent)
            .where(PaymentEvent.event_type == "penalty_opened")
        )
    assert opened == 1


# ---------- failure and retry ----------


def test_a_failed_charge_leaves_the_booking_completed_and_the_exit_logged_PEN_R5_R7(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    booking_id = leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    provider.penalty_fail = True
    assert collect(session_factory, provider) == 0
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.failure_reason, penalty.retry_count) == (
        "FAILED",
        "card_declined",
        1,
    )
    assert penalty.next_retry_at == clock.now() + timedelta(minutes=30)  # backoff
    with session_factory() as session:
        booking = session.get(Booking, uuid.UUID(booking_id))
        assert booking is not None
        assert (booking.status, booking.late_fee_paise) == ("COMPLETED", FEE_TWO_BLOCKS)
        exits = session.scalars(
            select(EntryLog).where(EntryLog.action == "EXIT", EntryLog.success.is_(True))
        ).all()
    assert len(exits) == 1  # PEN-R5: the exit record stands
    # PEN-F7: the debt stays visible to the driver as still owed.
    seen = client.get(f"{API}/payments", headers=driver, params={"booking_id": booking_id})
    fee = next(item for item in seen.json()["items"] if item["payment_type"] == "PENALTY")
    assert (fee["status"], fee["collection_status"], fee["retry_count"]) == (
        "FAILED",
        "PENDING_COLLECTION",
        1,
    )
    run_outbox(session_factory)
    assert {("penalty_failed", "IN_APP"), ("penalty_failed", "EMAIL")} <= set(
        kinds(session_factory, driver_id)
    )


def test_a_failed_charge_is_retried_with_backoff_and_succeeds_later_PEN_F7_R6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    provider.penalty_fail = True
    collect(session_factory, provider)
    first_failure = clock.now()
    assert collect(session_factory, provider) == 0  # not due yet
    assert the_penalty(session_factory).retry_count == 1

    clock.freeze(first_failure + timedelta(minutes=30))
    collect(session_factory, provider)  # the second attempt fails too
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.retry_count) == ("FAILED", 2)
    assert penalty.next_retry_at == clock.now() + timedelta(hours=1)

    provider.penalty_fail = False
    clock.freeze(clock.now() + timedelta(hours=1))
    assert collect(session_factory, provider) == 1
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.retry_count, penalty.failure_reason) == ("CAPTURED", 3, None)
    run_outbox(session_factory)
    # Two failed attempts, one message about them; then the charge.
    sent = kinds(session_factory, driver_id)
    assert sent.count(("penalty_failed", "IN_APP")) == 1
    assert sent.count(("penalty_failed", "EMAIL")) == 1
    assert ("penalty_charged", "IN_APP") in sent


def test_after_five_failed_attempts_an_admin_must_act_PEN_F7(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    admin_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    leave(
        client, session_factory, bearer(settings, driver_id), spot, key, late=timedelta(minutes=26)
    )
    provider.penalty_fail = True
    for attempt in range(1, 6):
        assert collect(session_factory, provider) == 0
        penalty = the_penalty(session_factory)
        assert (penalty.status, penalty.retry_count) == ("FAILED", attempt)
        if penalty.next_retry_at is not None:
            clock.freeze(penalty.next_retry_at)
    assert penalty.next_retry_at is None  # no sixth automatic attempt
    clock.freeze(clock.now() + timedelta(days=2))
    assert collect(session_factory, provider) == 0
    assert the_penalty(session_factory).retry_count == 5

    admin, driver = bearer(settings, admin_id), bearer(settings, driver_id)
    queue = client.get(f"{API}/admin/penalties", headers=admin, params={"state": "needs_attention"})
    assert queue.status_code == 200, queue.text
    (item,) = queue.json()["items"]
    assert item["needs_attention"] is True
    assert (item["collection_status"], item["retry_count"]) == ("PENDING_COLLECTION", 5)
    owed = client.get(f"{API}/admin/penalties", headers=admin).json()
    assert [entry["id"] for entry in owed["items"]] == [item["id"]]
    assert client.get(f"{API}/admin/penalties", headers=driver).status_code == 403


def test_a_provider_outage_counts_as_a_failed_attempt(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))

    class Down(MockProvider):
        def charge_saved_method(self, **_: Any) -> ProviderCharge:
            raise ProviderError("timeout")

    collect(session_factory, Down("secret"))
    penalty = the_penalty(session_factory)
    assert (penalty.status, penalty.failure_reason) == ("FAILED", "provider_unavailable")


class Recording(MockProvider):
    def __init__(self) -> None:
        super().__init__("secret")
        self.keys: list[str] = []
        self.on_charge: Callable[[], None] = lambda: None

    def charge_saved_method(self, **kwargs: Any) -> ProviderCharge:
        self.keys.append(kwargs["idempotency_key"])
        self.on_charge()
        return super().charge_saved_method(**kwargs)


def test_a_charge_cut_short_is_asked_again_with_the_same_key(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    """A worker that dies between the provider's answer and recording it: the lease runs out,
    and the next attempt reuses the attempt key, so a real provider would answer the first
    charge instead of making a second one."""
    booking_id = leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    provider = Recording()

    def die() -> None:
        raise SystemExit  # the worker process ends mid-charge

    provider.on_charge = die
    with pytest.raises(SystemExit), session_factory() as session:
        payment_service.collect_penalties(session, provider)
    assert the_penalty(session_factory).status == "PENDING"  # claimed, answer unknown
    assert collect(session_factory, provider) == 0  # the lease still holds

    provider.on_charge = lambda: None
    clock.freeze(clock.now() + payment_service.PENALTY_LEASE)
    assert collect(session_factory, provider) == 1
    assert provider.keys == [f"penalty:{booking_id}:1"] * 2
    assert the_penalty(session_factory).retry_count == 1


# ---------- admins (spec 11.5: waive or collect, audited) ----------


def audit_actions(session_factory: sessionmaker[Session]) -> list[tuple[str, Any]]:
    with session_factory() as session:
        return [
            (row.action, row.after)
            for row in session.scalars(
                select(AuditLog)
                .where(AuditLog.action.like("payment.penalty%"))
                .order_by(AuditLog.id)
            )
        ]


def test_an_admin_waives_an_owed_fee_with_a_reason(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    provider.penalty_fail = True
    collect(session_factory, provider)
    penalty_id = the_penalty(session_factory).id
    url = f"{API}/admin/penalties/{penalty_id}/waive"
    admin, driver = bearer(settings, admin_id), bearer(settings, driver_id)

    assert client.post(url, headers=admin, json={"reason": ""}).status_code == 422
    assert client.post(url, headers=driver, json={"reason": "Gate jammed"}).status_code == 403
    waived = client.post(url, headers=admin, json={"reason": "The barrier jammed"})
    assert waived.status_code == 200, waived.text
    body = waived.json()
    assert (body["status"], body["collection_status"], body["reason"]) == (
        "WAIVED",
        "WAIVED",
        "The barrier jammed",
    )
    assert body["needs_attention"] is False and body["next_retry_at"] is None
    again = client.post(url, headers=admin, json={"reason": "The barrier jammed"})
    assert again.status_code == 200 and again.json()["status"] == "WAIVED"  # idempotent
    assert audit_actions(session_factory) == [
        ("payment.penalty_waive", {"status": "WAIVED", "reason": "The barrier jammed"})
    ]
    clock.freeze(clock.now() + timedelta(days=1))
    provider.penalty_fail = False
    assert collect(session_factory, provider) == 0  # never charged after a waiver
    admin = bearer(settings, admin_id)
    retried = client.post(f"{API}/admin/penalties/{penalty_id}/retry", headers=admin)
    assert retried.status_code == 409
    assert retried.json()["error"]["details"] == {"status": "WAIVED"}
    run_outbox(session_factory)
    assert ("penalty_waived", "IN_APP") in kinds(session_factory, driver_id)
    assert ("penalty_waived", "EMAIL") not in kinds(session_factory, driver_id)


def test_an_admin_charges_a_fee_again_after_the_attempts_ran_out(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    provider.penalty_fail = True
    with session_factory() as session:  # five failed attempts already
        penalty = session.scalars(select(Payment).where(Payment.payment_type == "PENALTY")).one()
        penalty.status, penalty.retry_count, penalty.next_retry_at = "FAILED", 5, None
        session.commit()
        penalty_id = penalty.id
    url = f"{API}/admin/penalties/{penalty_id}/retry"

    failed = client.post(url, headers=admin)  # the card is still declined
    assert failed.status_code == 200, failed.text
    assert (failed.json()["status"], failed.json()["retry_count"]) == ("FAILED", 6)
    assert failed.json()["needs_attention"] is True

    provider.penalty_fail = False
    collected = client.post(url, headers=admin)
    assert collected.status_code == 200, collected.text
    assert (collected.json()["status"], collected.json()["collection_status"]) == (
        "CAPTURED",
        "COLLECTED",
    )
    assert len(penalty_balances(session_factory, penalty_id)) == 2
    assert client.post(url, headers=admin).status_code == 409  # already collected
    waive = client.post(
        f"{API}/admin/penalties/{penalty_id}/waive", headers=admin, json={"reason": "Too late"}
    )
    assert waive.status_code == 409
    assert [action for action, _ in audit_actions(session_factory)] == [
        "payment.penalty_retry",
        "payment.penalty_retry",
    ]
    missing = client.post(f"{API}/admin/penalties/{uuid.uuid4()}/retry", headers=admin)
    assert missing.status_code == 404
    listed = client.get(f"{API}/admin/penalties", headers=admin, params={"state": "collected"})
    assert [item["id"] for item in listed.json()["items"]] == [str(penalty_id)]


def test_a_fee_being_charged_cannot_be_waived_or_retried(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    leave(client, session_factory, driver, spot, key, late=timedelta(minutes=26))
    with session_factory() as session:
        penalty = session.scalars(select(Payment).where(Payment.payment_type == "PENALTY")).one()
        penalty.status = "PENDING"
        session.commit()
        penalty_id = penalty.id
    for action, body in (("retry", None), ("waive", {"reason": "Jammed barrier"})):
        response = client.post(
            f"{API}/admin/penalties/{penalty_id}/{action}", headers=admin, json=body
        )
        assert response.status_code == 409
        assert "being charged right now" in response.json()["error"]["message"]


# ---------- the policy in force when the booking was made (PEN-R2, PEN-R3) ----------


def test_policy_changes_do_not_affect_an_existing_booking_PEN_R2_R3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    start = clock.now() + timedelta(hours=1)
    end = start + timedelta(hours=2)
    booking, _ = paid_booking(client, driver, spot, start, end)  # Rs 50 a block, host 80%
    run_outbox(session_factory)
    token = qr_token(client, driver, booking["id"])
    with session_factory() as session:  # the platform changes its policy afterwards
        session.add_all(
            [
                PlatformConfigEntry(
                    key="penalty_policy",
                    value={"grace_minutes": 0, "block_minutes": 5, "fee_per_block_paise": 20_000},
                ),
                PlatformConfigEntry(key="penalty_host_share_bps", value=5_000),
            ]
        )
        session.commit()
    clock.freeze(start)
    scan(client, key, token, "ENTRY")
    clock.freeze(end + timedelta(minutes=26))
    assert scan(client, key, token, "EXIT")["late"]["fee_paise"] == FEE_TWO_BLOCKS
    run_outbox(session_factory)
    collect(session_factory, provider)
    penalty = the_penalty(session_factory)
    assert penalty.amount_paise == FEE_TWO_BLOCKS
    assert sorted(penalty_balances(session_factory, penalty.id)) == [
        ("HOST_AVAILABLE", "PENALTY", 8_000),
        ("PLATFORM_PENALTY", "PENALTY", 2_000),
    ]
