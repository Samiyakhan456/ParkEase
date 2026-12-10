"""Payments (spec 8.7, 11.1-11.3) through the API against real PostgreSQL: intents, signed
webhooks, duplicates, out-of-order and mismatched events, failure, late payment, the two
payment policies, and confirmation recovery through the outbox and reconciliation."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.main import create_app
from app.modules.booking import service as booking_service
from app.modules.booking.models import Booking, BookingStatusHistory
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry, Payment, PaymentEvent
from app.modules.payment.providers.base import ProviderError, ProviderIntent
from app.modules.payment.providers.mock import SIGNATURE_HEADER, HttpWebhookSender, MockProvider
from app.worker import build_registry
from tests.conftest import RecordingMessenger
from tests.factories import (
    bearer,
    book,
    create_user,
    insert_host,
    insert_listing,
    mock_provider,
    paid_booking,
    signed_webhook,
    start_payment,
    webhook,
    window,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def driver(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory))


def listing(
    session_factory: sessionmaker[Session], **attributes: Any
) -> tuple[uuid.UUID, uuid.UUID]:
    """A live listing (hourly ₹50 unless given) and its host's id."""
    host_id = insert_host(session_factory)
    return insert_listing(session_factory, host_id, LAT, LNG, **attributes), host_id


def payment(session_factory: sessionmaker[Session], payment_id: str | uuid.UUID) -> Payment:
    with session_factory() as session:
        row = session.get(Payment, uuid.UUID(str(payment_id)))
        assert row is not None
        return row


def booking_row(session_factory: sessionmaker[Session], booking_id: str) -> Booking:
    with session_factory() as session:
        row = session.get(Booking, uuid.UUID(booking_id))
        assert row is not None
        return row


def provider_events(session_factory: sessionmaker[Session], payment_id: str) -> list[PaymentEvent]:
    """Events the provider sent (not ParkEase's own `internal:` records)."""
    with session_factory() as session:
        return list(
            session.execute(
                select(PaymentEvent)
                .where(
                    PaymentEvent.payment_id == uuid.UUID(payment_id),
                    PaymentEvent.provider_event_id.not_like("internal:%"),
                )
                .order_by(PaymentEvent.id)
            ).scalars()
        )


def ledger(session_factory: sessionmaker[Session], booking_id: str) -> list[tuple[str, str, int]]:
    with session_factory() as session:
        rows = session.execute(
            select(LedgerEntry.account, LedgerEntry.entry_type, LedgerEntry.amount_paise)
            .where(LedgerEntry.booking_id == uuid.UUID(booking_id))
            .order_by(LedgerEntry.id)
        ).all()
        return [(row[0], row[1], row[2]) for row in rows]


def confirmations(session_factory: sessionmaker[Session], booking_id: str) -> list[tuple[Any, ...]]:
    with session_factory() as session:
        rows = session.execute(
            select(
                BookingStatusHistory.from_status,
                BookingStatusHistory.actor,
                BookingStatusHistory.reason,
            )
            .where(
                BookingStatusHistory.booking_id == uuid.UUID(booking_id),
                BookingStatusHistory.to_status == "CONFIRMED",
            )
            .order_by(BookingStatusHistory.id)
        ).all()
        return [tuple(row) for row in rows]


def topics(session_factory: sessionmaker[Session]) -> list[str]:
    with session_factory() as session:
        return list(session.execute(select(OutboxEvent.topic).order_by(OutboxEvent.id)).scalars())


def expire_holds(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        count = booking_service.expire_holds(session)
        session.commit()
        return count


def started(
    client: TestClient,
    driver: dict[str, str],
    spot: uuid.UUID,
    start: datetime,
    end: datetime,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A PENDING booking whose payment has been started: (booking, intent)."""
    created = book(client, driver, spot, start, end)
    assert created.status_code == 201, created.text
    return created.json(), start_payment(client, driver, created.json()["id"])


# ---------- intents (PAY-F1/F2) ----------


def test_a_booking_opens_its_payment_and_the_intent_starts_it_PAY_F1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    opened = payment(session_factory, created["payment_id"])  # spec 10 step 5
    assert (opened.status, opened.payment_type, opened.amount_paise) == (
        "CREATED",
        "BOOKING",
        created["price"]["amount_paise"],
    )
    assert opened.booking_id == uuid.UUID(created["id"])
    assert opened.idempotency_key == f"booking:{created['id']}"

    intent = start_payment(client, driver, created["id"])
    assert intent["status"] == "PENDING"
    assert intent["payment_id"] == created["payment_id"]
    assert intent["provider"] == "mock"
    assert intent["provider_transaction_id"].startswith("mock_txn_")
    assert intent["checkout_url"] == f"/checkout.html?booking={created['id']}"
    assert intent["reserved_until"] == created["reserved_until"]
    assert intent["mock_gateway"] is True
    # PAY-F2: asking again returns the same payment, not a second intent.
    assert start_payment(client, driver, created["id"]) == intent
    with session_factory() as session:
        kinds = session.execute(
            select(PaymentEvent.event_type)
            .where(PaymentEvent.payment_id == opened.id)
            .order_by(PaymentEvent.id)
        ).scalars()
        assert list(kinds) == ["created", "intent_created"]


def test_only_the_bookings_driver_can_pay_it(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    stranger = bearer(settings, create_user(session_factory))
    for headers, booking_id in ((stranger, created["id"]), (driver, str(uuid.uuid4()))):
        response = client.post(
            f"{API}/payments/intents", headers=headers, json={"booking_id": booking_id}
        )
        assert (response.status_code, response.json()["error"]["code"]) == (404, "NOT_FOUND")
    anonymous = client.post(f"{API}/payments/intents", json={"booking_id": created["id"]})
    assert anonymous.status_code == 401


def test_a_hold_that_has_ended_cannot_be_paid(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    clock.freeze(frozen_clock + timedelta(minutes=10, seconds=1))  # TTL 10 minutes
    response = client.post(
        f"{API}/payments/intents", headers=driver, json={"booking_id": created["id"]}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (409, "INVALID_TRANSITION")
    assert "hold" in response.json()["error"]["message"]
    assert payment(session_factory, created["payment_id"]).status == "CREATED"


class DownProvider(MockProvider):
    def create_intent(self, **_: Any) -> ProviderIntent:
        raise ProviderError("provider down")


def test_a_provider_outage_is_reported_and_changes_nothing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    working = mock_provider(client)
    client.app.state.payment_provider = DownProvider("secret")  # type: ignore[attr-defined]
    response = client.post(
        f"{API}/payments/intents", headers=driver, json={"booking_id": created["id"]}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (503, "PROVIDER_UNAVAILABLE")
    assert payment(session_factory, created["payment_id"]).status == "CREATED"
    client.app.state.payment_provider = working  # type: ignore[attr-defined]
    assert start_payment(client, driver, created["id"])["status"] == "PENDING"


def test_payment_intents_are_rate_limited(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    created = book(client, driver, spot, *window(frozen_clock)).json()
    statuses = [
        client.post(
            f"{API}/payments/intents", headers=driver, json={"booking_id": created["id"]}
        ).status_code
        for _ in range(31)
    ]
    assert statuses == [200] * 30 + [429]


# ---------- capture (PAY-F3, BOOK-R4) ----------


def test_a_captured_payment_confirms_the_booking_and_writes_the_ledger_BOOK_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, host_id = listing(session_factory)
    booking, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    paid = payment(session_factory, intent["payment_id"])
    assert paid.status == "CAPTURED"
    assert paid.next_retry_at is None  # settled: nothing left for reconciliation
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"
    assert confirmations(session_factory, booking["id"]) == [
        ("PENDING", "payment", "payment_received")
    ]
    amount = booking["price"]["amount_paise"]
    assert ledger(session_factory, booking["id"]) == [
        (f"HOST_PENDING:{host_id}", "CAPTURE", amount - amount // 10),  # 10% commission
        ("PLATFORM_COMMISSION", "COMMISSION", amount // 10),
    ]
    assert "payment.captured" in topics(session_factory)
    shown = client.get(f"{API}/bookings/{booking['id']}", headers=driver).json()
    assert (shown["status"], shown["payment_id"]) == ("CONFIRMED", intent["payment_id"])


# ---------- signature (PAY-R1) ----------


def test_only_correctly_signed_webhooks_are_accepted_PAY_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    body, headers = signed_webhook(mock_provider(client), "captured", txn, amount)
    forged, forged_headers = signed_webhook(MockProvider("another-secret"), "captured", txn, amount)
    attempts = [
        (body.replace(str(amount).encode(), str(amount - 1).encode()), headers),  # tampered
        (body, {"Content-Type": "application/json"}),  # unsigned
        (body, {**headers, SIGNATURE_HEADER: headers[SIGNATURE_HEADER].upper()}),
        (forged, forged_headers),  # signed with the wrong secret
    ]
    for content, attempt_headers in attempts:
        response = client.post(
            f"{API}/webhooks/payments/mock", content=content, headers=attempt_headers
        )
        assert (response.status_code, response.json()["error"]["code"]) == (
            401,
            "INVALID_SIGNATURE",
        )
    garbage = b'{"id": "evt_1"}'
    response = client.post(
        f"{API}/webhooks/payments/mock",
        content=garbage,
        headers={SIGNATURE_HEADER: mock_provider(client).sign(garbage)},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (400, "VALIDATION_ERROR")
    assert provider_events(session_factory, intent["payment_id"]) == []
    assert payment(session_factory, intent["payment_id"]).status == "PENDING"
    assert booking_row(session_factory, booking["id"]).status == "PENDING"


def test_webhooks_for_unknown_payments_or_providers_are_not_found(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    response = webhook(client, "captured", "mock_txn_nobody", 5000)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "NOT_FOUND")
    other = client.post(f"{API}/webhooks/payments/razorpay", content=b"{}")
    assert other.status_code == 404


# ---------- duplicates and order (PAY-R2/R3, spec 11.3 step 4) ----------


def test_a_repeated_webhook_is_applied_once_PAY_R2_PAY_R3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    body, headers = signed_webhook(
        mock_provider(client), "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    replies = [
        client.post(f"{API}/webhooks/payments/mock", content=body, headers=headers).json()
        for _ in range(3)
    ]
    assert replies == [{"status": "applied"}, {"status": "duplicate"}, {"status": "duplicate"}]
    # A different event with the same news changes nothing either.
    again = webhook(client, "captured", intent["provider_transaction_id"], intent["amount_paise"])
    assert again.json() == {"status": "ignored"}
    assert len(provider_events(session_factory, intent["payment_id"])) == 2
    assert len(ledger(session_factory, booking["id"])) == 2  # one capture
    assert len(confirmations(session_factory, booking["id"])) == 1
    assert topics(session_factory).count("payment.captured") == 1


def test_an_event_that_would_move_backwards_is_recorded_and_ignored(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    for late in ("authorized", "failed"):
        reply = webhook(client, late, txn, amount, failure_reason="card_declined")
        assert reply.json() == {"status": "ignored"}
    events = provider_events(session_factory, intent["payment_id"])
    assert [(e.event_type, e.anomaly, e.to_status) for e in events] == [
        ("captured", None, "CAPTURED"),
        ("authorized", "OUT_OF_ORDER", "CAPTURED"),
        ("failed", "OUT_OF_ORDER", "CAPTURED"),
    ]
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"


@pytest.mark.parametrize(("amount_change", "currency"), [(-1, "INR"), (0, "USD")])
def test_an_event_for_the_wrong_amount_is_flagged_and_changes_nothing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    amount_change: int,
    currency: str,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    reply = webhook(
        client,
        "captured",
        intent["provider_transaction_id"],
        intent["amount_paise"] + amount_change,
        currency=currency,
    )
    assert reply.json() == {"status": "ignored"}
    [event] = provider_events(session_factory, intent["payment_id"])
    assert event.anomaly == "AMOUNT_MISMATCH"
    assert payment(session_factory, intent["payment_id"]).status == "PENDING"
    assert booking_row(session_factory, booking["id"]).status == "PENDING"
    assert ledger(session_factory, booking["id"]) == []


# ---------- failure (PAY-F5, BOOK-R6) ----------


def test_a_failed_payment_fails_the_booking_and_frees_the_space_BOOK_R6(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory, capacity=1)
    start, end = window(frozen_clock)
    booking, intent = started(client, driver, spot, start, end)
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    failed = webhook(client, "failed", txn, amount, failure_reason="card_declined")
    assert failed.json() == {"status": "applied"}
    row = payment(session_factory, intent["payment_id"])
    assert (row.status, row.failure_reason) == ("FAILED", "card_declined")
    assert booking_row(session_factory, booking["id"]).status == "FAILED"
    assert "payment.failed" in topics(session_factory)
    # A capture reported after the failure never confirms the booking.
    assert webhook(client, "captured", txn, amount).json() == {"status": "ignored"}
    assert booking_row(session_factory, booking["id"]).status == "FAILED"
    assert ledger(session_factory, booking["id"]) == []
    # The only space is free again.
    other = bearer(settings, create_user(session_factory))
    assert book(client, other, spot, start, end).status_code == 201
    # Asking to pay the failed booking shows the failure instead of starting again.
    shown = start_payment(client, driver, booking["id"])
    assert (shown["status"], shown["reserved_until"]) == ("FAILED", None)


# ---------- late payment (spec 9.1, DECISIONS D47) ----------


def test_a_payment_after_the_hold_expired_revives_the_booking_D47(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory, capacity=1)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    clock.freeze(frozen_clock + timedelta(minutes=11))
    assert expire_holds(session_factory) == 1
    assert booking_row(session_factory, booking["id"]).status == "EXPIRED"
    captured = webhook(
        client, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    assert captured.json() == {"status": "applied"}
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"
    assert confirmations(session_factory, booking["id"]) == [("EXPIRED", "payment", "late_payment")]
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"


def test_a_revived_booking_takes_another_free_space_D47(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory, capacity=2)
    start, end = window(frozen_clock)
    booking, intent = started(client, driver, spot, start, end)
    clock.freeze(frozen_clock + timedelta(minutes=11))
    expire_holds(session_factory)
    other = book(client, bearer(settings, create_user(session_factory)), spot, start, end).json()
    assert other["slot_index"] == booking["slot_index"]  # its old space went to someone else
    webhook(client, "captured", intent["provider_transaction_id"], intent["amount_paise"])
    revived = booking_row(session_factory, booking["id"])
    assert (revived.status, revived.slot_index) == ("CONFIRMED", 3 - other["slot_index"])


@pytest.mark.parametrize("why", ["space_taken", "window_over"])
def test_a_late_payment_that_cannot_be_honoured_is_refunded_in_full(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    why: str,
) -> None:
    spot, host_id = listing(session_factory, capacity=1)
    start, end = window(frozen_clock)
    booking, intent = started(client, driver, spot, start, end)
    if why == "space_taken":
        clock.freeze(frozen_clock + timedelta(minutes=11))
        expire_holds(session_factory)
        other = bearer(settings, create_user(session_factory))
        assert book(client, other, spot, start, end).status_code == 201
    else:
        clock.freeze(end + timedelta(minutes=1))
        expire_holds(session_factory)
    captured = webhook(
        client, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    assert captured.json() == {"status": "applied"}
    assert booking_row(session_factory, booking["id"]).status == "EXPIRED"
    original = payment(session_factory, intent["payment_id"])
    assert original.status == "REFUNDED"  # paid back at once, inline
    with session_factory() as session:
        [refund] = session.execute(
            select(Payment).where(Payment.original_payment_id == original.id)
        ).scalars()
    assert (refund.payment_type, refund.status, refund.amount_paise, refund.reason) == (
        "REFUND",
        "REFUNDED",
        original.amount_paise,
        "booking_unavailable",
    )
    assert refund.provider_transaction_id is not None
    assert refund.provider_transaction_id.startswith("mock_rfnd_")
    entries = ledger(session_factory, booking["id"])
    assert sum(amount for _, _, amount in entries) == 0
    host = [amount for account, _, amount in entries if account == f"HOST_PENDING:{host_id}"]
    assert sum(host) == 0
    assert "payment.refunded" in topics(session_factory)


# ---------- payment policy (BOOK-R4) ----------


@pytest.fixture
def two_step_client(settings: Settings, app: Any, messenger: RecordingMessenger) -> Any:
    """An app with PAYMENT_POLICY=authorize_then_capture."""
    two_step = create_app(settings.model_copy(update={"payment_policy": "authorize_then_capture"}))
    two_step.state.messenger = messenger
    with TestClient(two_step) as test_client:
        yield test_client


def test_authorize_then_capture_confirms_at_authorization_BOOK_R4(
    two_step_client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(two_step_client, driver, spot, *window(frozen_clock))
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    assert webhook(two_step_client, "authorized", txn, amount).json() == {"status": "applied"}
    assert payment(session_factory, intent["payment_id"]).status == "AUTHORIZED"
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"
    assert ledger(session_factory, booking["id"]) == []  # no money has moved yet
    assert webhook(two_step_client, "captured", txn, amount).json() == {"status": "applied"}
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"
    assert len(ledger(session_factory, booking["id"])) == 2
    assert len(confirmations(session_factory, booking["id"])) == 1


def test_capture_on_success_waits_for_the_capture_BOOK_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    assert webhook(client, "authorized", txn, amount).json() == {"status": "applied"}
    assert payment(session_factory, intent["payment_id"]).status == "AUTHORIZED"
    assert booking_row(session_factory, booking["id"]).status == "PENDING"
    assert "payment.authorized" not in topics(session_factory)
    webhook(client, "captured", txn, amount)
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"


# ---------- recovery (PAY-R4, spec 11.3 steps 6-7) ----------


def break_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("the booking side failed")

    monkeypatch.setattr(booking_service, "confirm_from_payment", broken)


def test_a_capture_whose_confirmation_fails_is_confirmed_by_the_outbox_PAY_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    break_confirmation(monkeypatch)
    captured = webhook(
        client, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    assert captured.json() == {"status": "applied"}  # the provider is answered 200 regardless
    paid = payment(session_factory, intent["payment_id"])
    assert paid.status == "CAPTURED"
    assert paid.next_retry_at == frozen_clock + timedelta(seconds=30)
    assert booking_row(session_factory, booking["id"]).status == "PENDING"
    monkeypatch.undo()
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"
    assert payment(session_factory, intent["payment_id"]).next_retry_at is None


def test_reconciliation_confirms_what_the_webhook_and_outbox_could_not_PAY_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = started(client, driver, spot, *window(frozen_clock))
    break_confirmation(monkeypatch)
    webhook(client, "captured", intent["provider_transaction_id"], intent["amount_paise"])
    OutboxDispatcher(session_factory, build_registry()).run_batch()  # fails, retries later
    monkeypatch.undo()
    with session_factory() as session:
        assert payment_service.reconcile(session) == 0  # within the 30 s grace
        session.commit()
    clock.freeze(frozen_clock + timedelta(seconds=31))
    with session_factory() as session:
        assert payment_service.reconcile(session) == 1
        session.commit()
    assert booking_row(session_factory, booking["id"]).status == "CONFIRMED"
    with session_factory() as session:
        assert payment_service.reconcile(session) == 0  # settled: nothing due
    # The outbox retry, when it comes, finds the booking settled and does nothing.
    clock.freeze(frozen_clock + timedelta(minutes=10))
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    with session_factory() as session:
        failed = session.scalar(
            select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status != "DONE")
        )
    assert failed == 0
    assert len(confirmations(session_factory, booking["id"])) == 1


def test_reconciliation_isolates_a_payment_it_cannot_settle(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spot, _ = listing(session_factory, capacity=2)
    first, first_intent = started(client, driver, spot, *window(frozen_clock))
    second, second_intent = started(
        client, driver, spot, *window(frozen_clock, starts_in=timedelta(days=2))
    )
    break_confirmation(monkeypatch)
    for intent in (first_intent, second_intent):
        webhook(client, "captured", intent["provider_transaction_id"], intent["amount_paise"])
    monkeypatch.undo()
    real = booking_service.confirm_from_payment

    def fails_for_first(session: Session, booking_id: uuid.UUID, payment_id: uuid.UUID) -> Any:
        if str(booking_id) == first["id"]:
            raise RuntimeError("still broken")
        return real(session, booking_id, payment_id)

    monkeypatch.setattr(booking_service, "confirm_from_payment", fails_for_first)
    clock.freeze(frozen_clock + timedelta(seconds=31))
    with session_factory() as session:
        assert payment_service.reconcile(session) == 1
        session.commit()
    assert booking_row(session_factory, second["id"]).status == "CONFIRMED"
    assert booking_row(session_factory, first["id"]).status == "PENDING"
    retry_at = payment(session_factory, first_intent["payment_id"]).next_retry_at
    assert retry_at == frozen_clock + timedelta(seconds=31) + timedelta(minutes=5)


# ---------- reading (PAY-F4/F8) ----------


def test_drivers_read_their_own_payments_and_admins_read_any_PAY_F8(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory, capacity=2)
    _, paid = paid_booking(client, driver, spot, *window(frozen_clock))
    clock.freeze(frozen_clock + timedelta(minutes=1))
    started(client, driver, spot, *window(frozen_clock, starts_in=timedelta(days=2)))
    page = client.get(f"{API}/payments", headers=driver).json()
    assert page["total"] == 2
    assert [item["status"] for item in page["items"]] == ["PENDING", "CAPTURED"]  # newest first
    captured = client.get(f"{API}/payments?status=CAPTURED", headers=driver).json()
    assert [item["id"] for item in captured["items"]] == [paid["payment_id"]]
    one = client.get(f"{API}/payments/{paid['payment_id']}", headers=driver).json()
    assert (one["status"], one["refunded_paise"], one["payment_type"]) == ("CAPTURED", 0, "BOOKING")
    stranger = bearer(settings, create_user(session_factory))
    hidden = client.get(f"{API}/payments/{paid['payment_id']}", headers=stranger)
    assert hidden.status_code == 404
    assert client.get(f"{API}/payments", headers=stranger).json()["total"] == 0
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    assert client.get(f"{API}/payments/{paid['payment_id']}", headers=admin).status_code == 200


# ---------- odds and ends ----------


def test_refunded_webhooks_are_recorded_but_change_nothing(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    """Refunds settle from the provider's answer to the refund call (DECISIONS D49)."""
    spot, _ = listing(session_factory)
    _, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    txn, amount = intent["provider_transaction_id"], intent["amount_paise"]
    assert webhook(client, "refunded", txn, amount).json() == {"status": "ignored"}
    assert payment(session_factory, intent["payment_id"]).status == "CAPTURED"
    assert [e.event_type for e in provider_events(session_factory, intent["payment_id"])] == [
        "captured",
        "refunded",
    ]


def test_settling_twice_does_nothing_the_second_time_PAY_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    booking, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    with session_factory() as session:
        payment_service.settle_now(session, mock_provider(client), uuid.UUID(intent["payment_id"]))
    assert len(confirmations(session_factory, booking["id"])) == 1


def test_the_mock_gateway_reports_an_unreachable_api(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    _, intent = started(client, driver, spot, *window(frozen_clock))
    client.app.state.webhook_sender = HttpWebhookSender("http://127.0.0.1:9", timeout=2)  # type: ignore[attr-defined]
    response = client.post(
        f"{API}/dev/mock-gateway/{intent['provider_transaction_id']}/complete?outcome=success"
    )
    assert (response.status_code, response.json()["error"]["code"]) == (503, "PROVIDER_UNAVAILABLE")
    assert payment(session_factory, intent["payment_id"]).status == "PENDING"


def test_payments_can_be_listed_by_type_PAY_F8(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    spot, _ = listing(session_factory)
    start, end = window(frozen_clock)
    driver_id = create_user(session_factory)
    booking, intent = paid_booking(client, bearer(settings, driver_id), spot, start, end)
    clock.freeze(start - timedelta(hours=1))  # inside 2 hours: a 50% refund
    driver = bearer(settings, driver_id)
    cancelled = client.post(f"{API}/bookings/{booking['id']}/cancel", headers=driver).json()
    assert cancelled["refund_paise"] == intent["amount_paise"] // 2
    OutboxDispatcher(session_factory, build_registry()).run_batch()
    # The cancellation handler running again (a retried event) gets the same refund back.
    with session_factory() as session:
        again = payment_service.refund_cancelled_booking(
            session, uuid.UUID(booking["id"]), cancelled["refund_paise"]
        )
        session.commit()
    refunds = client.get(f"{API}/payments?payment_type=REFUND", headers=driver).json()
    assert refunds["total"] == 1
    assert again is not None and str(again.id) == refunds["items"][0]["id"]
    assert refunds["items"][0]["original_payment_id"] == intent["payment_id"]
    assert client.get(f"{API}/payments?payment_type=BOOKING", headers=driver).json()["total"] == 1
