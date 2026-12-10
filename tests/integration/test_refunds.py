"""Refunds (spec 11.4, PAY-F6, PAY-R5, ADMIN-F6) against real PostgreSQL: by cancellation
policy, for listing deactivation, by admins (audited, idempotent), retried when the provider
fails, and never more than was captured."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry, Payment
from app.modules.payment.providers.base import ProviderError, ProviderRefund
from app.modules.payment.providers.mock import MockProvider
from app.worker import build_registry
from tests.factories import (
    bearer,
    book,
    create_user,
    insert_host,
    insert_listing,
    owner_headers,
    paid_booking,
    start_payment,
    webhook,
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


def listing(
    session_factory: sessionmaker[Session], **attributes: Any
) -> tuple[uuid.UUID, uuid.UUID]:
    host_id = insert_host(session_factory)
    return insert_listing(session_factory, host_id, LAT, LNG, **attributes), host_id


def payment(session_factory: sessionmaker[Session], payment_id: str | uuid.UUID) -> Payment:
    with session_factory() as session:
        row = session.get(Payment, uuid.UUID(str(payment_id)))
        assert row is not None
        return row


def refunds_of(session_factory: sessionmaker[Session], payment_id: str) -> list[Payment]:
    with session_factory() as session:
        return list(
            session.execute(
                select(Payment)
                .where(Payment.original_payment_id == uuid.UUID(payment_id))
                .order_by(Payment.created_at, Payment.id)
            ).scalars()
        )


def balances(session_factory: sessionmaker[Session], booking_id: str) -> dict[str, int]:
    with session_factory() as session:
        rows = session.execute(
            select(LedgerEntry.account, LedgerEntry.amount_paise).where(
                LedgerEntry.booking_id == uuid.UUID(booking_id)
            )
        ).all()
    totals: dict[str, int] = {}
    for account, amount in rows:
        totals[account.split(":")[0]] = totals.get(account.split(":")[0], 0) + amount
    return totals


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def process_refunds(session_factory: sessionmaker[Session], provider: MockProvider) -> int:
    with session_factory() as session:
        count = payment_service.process_refunds(session, provider)
        session.commit()
        return count


def provider_of(client: TestClient) -> MockProvider:
    app: FastAPI = client.app  # type: ignore[assignment]
    return app.state.payment_provider  # type: ignore[no-any-return]


def refund(
    client: TestClient,
    admin: dict[str, str],
    payment_id: str,
    amount_paise: int,
    *,
    key: str | None = None,
    reason: str = "Goodwill after a gate fault",
) -> Any:
    return client.post(
        f"{API}/admin/payments/{payment_id}/refund",
        headers={**admin, "Idempotency-Key": key or uuid.uuid4().hex},
        json={"amount_paise": amount_paise, "reason": reason},
    )


# ---------- cancellation (BOOK-R7, spec 11.4) ----------


@pytest.mark.parametrize(
    ("cancel_before_start", "share"),
    [(timedelta(hours=3), 1.0), (timedelta(hours=1), 0.5)],
    ids=["full", "partial"],
)
def test_a_cancelled_paid_booking_is_refunded_by_its_policy_BOOK_R7_PAY_F6(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    cancel_before_start: timedelta,
    share: float,
) -> None:
    spot, _ = listing(session_factory)
    start, end = window(frozen_clock)
    driver_id = create_user(session_factory)
    booking, intent = paid_booking(client, bearer(settings, driver_id), spot, start, end)
    amount = intent["amount_paise"]
    clock.freeze(start - cancel_before_start)
    driver = bearer(settings, driver_id)  # a token issued at the new time
    cancelled = client.post(f"{API}/bookings/{booking['id']}/cancel", headers=driver)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["refund_paise"] == int(amount * share)
    run_outbox(session_factory)  # booking.cancelled -> the refund is requested
    [requested] = refunds_of(session_factory, intent["payment_id"])
    assert (requested.status, requested.amount_paise, requested.reason) == (
        "CREATED",
        int(amount * share),
        "booking_cancelled",
    )
    run_outbox(session_factory)  # the same event again would not add a second refund
    assert process_refunds(session_factory, provider_of(client)) == 1
    [paid] = refunds_of(session_factory, intent["payment_id"])
    assert paid.status == "REFUNDED"
    original = payment(session_factory, intent["payment_id"])
    assert original.status == ("REFUNDED" if share == 1.0 else "PARTIALLY_REFUNDED")
    totals = balances(session_factory, booking["id"])
    kept = amount - int(amount * share)
    assert sum(totals.values()) == kept
    assert totals["PLATFORM_COMMISSION"] == kept // 10
    assert process_refunds(session_factory, provider_of(client)) == 0  # nothing left to pay
    shown = client.get(f"{API}/payments/{intent['payment_id']}", headers=driver).json()
    assert shown["refunded_paise"] == int(amount * share)


def test_cancelling_an_unpaid_booking_refunds_nothing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    cancelled = client.post(f"{API}/bookings/{created['id']}/cancel", headers=driver).json()
    assert cancelled["refund_paise"] == 0
    run_outbox(session_factory)
    assert refunds_of(session_factory, created["payment_id"]) == []


def test_paying_a_booking_after_cancelling_it_is_refunded_in_full(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    intent = start_payment(client, driver, created["id"])
    client.post(f"{API}/bookings/{created['id']}/cancel", headers=driver)
    webhook(client, "captured", intent["provider_transaction_id"], intent["amount_paise"])
    assert payment(session_factory, intent["payment_id"]).status == "REFUNDED"
    [paid] = refunds_of(session_factory, intent["payment_id"])
    assert (paid.amount_paise, paid.reason) == (intent["amount_paise"], "booking_unavailable")


def test_cancelling_a_listings_bookings_refunds_them_in_full_LIST_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    start, end = window(frozen_clock, starts_in=timedelta(hours=1))  # inside the 2-hour window
    booking, intent = paid_booking(client, driver, spot, start, end)
    owner = owner_headers(settings, session_factory, spot)
    deactivated = client.post(
        f"{API}/listings/{spot}/deactivate", headers=owner, json={"cancel_existing": True}
    )
    assert deactivated.status_code == 200, deactivated.text
    run_outbox(session_factory)
    assert process_refunds(session_factory, provider_of(client)) == 1
    [paid] = refunds_of(session_factory, intent["payment_id"])
    assert (paid.status, paid.amount_paise) == ("REFUNDED", intent["amount_paise"])
    assert sum(balances(session_factory, booking["id"]).values()) == 0


# ---------- admin refunds (ADMIN-F6, PAY-R5) ----------


def test_admins_refund_part_then_the_rest_audited_and_idempotent_ADMIN_F6_PAY_R5(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    amount, payment_id = intent["amount_paise"], intent["payment_id"]
    first = refund(client, admin, payment_id, 3000, key="refund-key-0001")
    assert first.status_code == 201, first.text
    body = first.json()
    assert (body["payment_type"], body["status"], body["amount_paise"]) == (
        "REFUND",
        "REFUNDED",
        3000,
    )
    assert (body["original_payment_id"], body["reason"]) == (
        payment_id,
        "Goodwill after a gate fault",
    )
    replay = refund(client, admin, payment_id, 3000, key="refund-key-0001")
    assert (replay.status_code, replay.json()) == (201, body)
    assert replay.headers["Idempotent-Replayed"] == "true"
    reused = refund(client, admin, payment_id, 4000, key="refund-key-0001")
    assert (reused.status_code, reused.json()["error"]["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert payment(session_factory, payment_id).status == "PARTIALLY_REFUNDED"

    too_much = refund(client, admin, payment_id, amount - 3000 + 1)
    assert (too_much.status_code, too_much.json()["error"]["code"]) == (
        409,
        "REFUND_EXCEEDS_CAPTURED",
    )
    assert too_much.json()["error"]["details"] == {
        "captured_paise": amount,
        "already_refunded_paise": 3000,
        "requested_paise": amount - 3000 + 1,
    }
    rest = refund(client, admin, payment_id, amount - 3000)
    assert rest.status_code == 201
    assert payment(session_factory, payment_id).status == "REFUNDED"
    after = refund(client, admin, payment_id, 1)
    assert (after.status_code, after.json()["error"]["code"]) == (409, "INVALID_TRANSITION")
    assert sum(balances(session_factory, booking["id"]).values()) == 0
    amounts = sorted(r.amount_paise for r in refunds_of(session_factory, payment_id))
    assert amounts == sorted([3000, amount - 3000])
    with session_factory() as session:
        audits = session.execute(
            select(AuditLog.action, AuditLog.after).where(AuditLog.entity_id == payment_id)
        ).all()
    assert [action for action, _ in audits] == ["payment.refund", "payment.refund"]
    assert audits[0][1]["amount_paise"] == 3000


def test_admin_refunds_are_checked(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory, capacity=2)
    _, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    payment_id = intent["payment_id"]
    unpaid = book(client, driver, spot, *window(frozen_clock, starts_in=timedelta(days=2))).json()[
        "payment_id"
    ]
    assert refund(client, driver, payment_id, 100).status_code == 403
    no_key = client.post(
        f"{API}/admin/payments/{payment_id}/refund",
        headers=admin,
        json={"amount_paise": 100, "reason": "Goodwill"},
    )
    assert (no_key.status_code, no_key.json()["error"]["code"]) == (422, "VALIDATION_ERROR")
    for amount, reason in ((0, "Goodwill"), (100, "no")):
        assert refund(client, admin, payment_id, amount, reason=reason).status_code == 422
    missing = refund(client, admin, str(uuid.uuid4()), 100)
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "NOT_FOUND")
    not_captured = refund(client, admin, unpaid, 100)
    assert (not_captured.status_code, not_captured.json()["error"]["code"]) == (
        409,
        "INVALID_TRANSITION",
    )
    first = refund(client, admin, payment_id, 100).json()
    of_a_refund = refund(client, admin, first["id"], 50)  # refunds are not refundable
    assert of_a_refund.status_code == 404
    assert len(refunds_of(session_factory, payment_id)) == 1


# ---------- provider failures (spec 11.4) ----------


class RefundsDown(MockProvider):
    def refund(self, **_: Any) -> ProviderRefund:
        raise ProviderError("provider down")


def test_a_refund_the_provider_cannot_pay_is_retried_then_paid(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    _, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    working = provider_of(client)
    client.app.state.payment_provider = RefundsDown("secret")  # type: ignore[attr-defined]
    created = refund(client, admin, intent["payment_id"], 2500)
    assert created.status_code == 201
    assert created.json()["status"] == "PENDING"  # requested; paid out later
    [pending] = refunds_of(session_factory, intent["payment_id"])
    assert (pending.retry_count, pending.next_retry_at) == (1, frozen_clock + timedelta(seconds=30))
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"
    assert process_refunds(session_factory, working) == 0  # not due yet
    clock.freeze(frozen_clock + timedelta(seconds=30))
    assert process_refunds(session_factory, working) == 1
    [paid] = refunds_of(session_factory, intent["payment_id"])
    assert (paid.status, paid.retry_count) == ("REFUNDED", 2)
    assert payment(session_factory, intent["payment_id"]).status == "PARTIALLY_REFUNDED"


def test_a_refund_still_failing_after_five_attempts_is_marked_failed(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    _, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    down = RefundsDown("secret")
    client.app.state.payment_provider = down  # type: ignore[attr-defined]
    refund(client, admin, intent["payment_id"], intent["amount_paise"])
    now = frozen_clock
    for _ in range(4):
        now += timedelta(hours=1)
        clock.freeze(now)
        assert process_refunds(session_factory, down) == 0
    [failed] = refunds_of(session_factory, intent["payment_id"])
    assert (failed.status, failed.retry_count, failed.failure_reason) == (
        "FAILED",
        5,
        "provider_unavailable",
    )
    assert failed.next_retry_at is None
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"
    # A failed refund does not count towards the cap: an admin can try again.
    client.app.state.payment_provider = MockProvider("secret")  # type: ignore[attr-defined]
    again = refund(client, admin, intent["payment_id"], intent["amount_paise"])
    assert (again.status_code, again.json()["status"]) == (201, "REFUNDED")


def test_a_refund_claimed_by_a_worker_that_died_is_retried_after_its_lease(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    start, end = window(frozen_clock)
    booking, intent = paid_booking(client, driver, spot, start, end)
    client.post(f"{API}/bookings/{booking['id']}/cancel", headers=driver)
    run_outbox(session_factory)
    with session_factory() as session:  # claimed, then the worker vanished
        assert len(payment_service._claim_refunds(session)) == 1
    assert process_refunds(session_factory, provider_of(client)) == 0
    clock.freeze(frozen_clock + timedelta(minutes=2))
    assert process_refunds(session_factory, provider_of(client)) == 1
    assert payment(session_factory, intent["payment_id"]).status == "REFUNDED"
