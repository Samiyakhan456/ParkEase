"""Payments over a real HTTP server (uvicorn in this process, real PostgreSQL):

- the dev-only mock gateway (spec 11.2) posts signed webhooks back to the API over HTTP, for
  each outcome: success, failure, duplicate, out_of_order;
- the same webhook delivered many times at once is applied exactly once (PAY-R2/R3);
- parallel admin refunds never add up to more than was captured (PAY-R5).
"""

import json
import threading
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.booking.models import Booking, BookingStatusHistory
from app.modules.payment.models import LedgerEntry, Payment, PaymentEvent
from app.modules.payment.providers.mock import HttpWebhookSender, MockProvider
from tests.factories import (
    bearer,
    booking_body,
    create_user,
    insert_host,
    insert_listing,
    signed_webhook,
    window,
)

LAT, LNG = 19.0596, 72.8295
Reply = tuple[int, Any]


def call(url: str, headers: dict[str, str], body: bytes | None = None) -> Reply:
    request = urllib.request.Request(  # noqa: S310 (a local test server)
        url, data=body if body is not None else b"{}", headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def post_json(url: str, headers: dict[str, str], document: dict[str, Any]) -> Reply:
    return call(url, {**headers, "Content-Type": "application/json"}, json.dumps(document).encode())


def all_at_once(tasks: list[Callable[[], Reply]]) -> list[Reply]:
    barrier = threading.Barrier(len(tasks))

    def run(task: Callable[[], Reply]) -> Reply:
        barrier.wait()
        return task()

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        return list(pool.map(run, tasks))


def pending_booking(
    server: str, headers: dict[str, str], session_factory: sessionmaker[Session], now: datetime
) -> tuple[dict[str, Any], dict[str, Any]]:
    spot = insert_listing(session_factory, insert_host(session_factory), LAT, LNG)
    status, booking = post_json(
        f"{server}/bookings",
        {**headers, "Idempotency-Key": uuid.uuid4().hex},
        booking_body(spot, *window(now)),
    )
    assert status == 201, booking
    status, intent = post_json(f"{server}/payments/intents", headers, {"booking_id": booking["id"]})
    assert status == 200, intent
    return booking, intent


def status_of(session_factory: sessionmaker[Session], booking_id: str) -> str:
    with session_factory() as session:
        row = session.get(Booking, uuid.UUID(booking_id))
        assert row is not None
        return row.status


@pytest.mark.parametrize(
    ("outcome", "types", "booking_status", "payment_status"),
    [
        ("success", ["captured"], "CONFIRMED", "CAPTURED"),
        ("failure", ["failed"], "FAILED", "FAILED"),
        ("duplicate", ["captured", "captured"], "CONFIRMED", "CAPTURED"),
        ("out_of_order", ["captured", "authorized"], "CONFIRMED", "CAPTURED"),
    ],
)
def test_the_mock_gateway_reports_each_outcome_through_signed_webhooks(
    app: FastAPI,
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    outcome: str,
    types: list[str],
    booking_status: str,
    payment_status: str,
) -> None:
    app.state.webhook_sender = HttpWebhookSender(server.removesuffix("/api/v1"))
    driver = bearer(settings, create_user(session_factory))
    booking, intent = pending_booking(server, driver, session_factory, frozen_clock)
    status, result = call(
        f"{server}/dev/mock-gateway/{intent['provider_transaction_id']}/complete?outcome={outcome}",
        {},
    )
    assert status == 200, result
    assert result["outcome"] == outcome
    assert [d["type"] for d in result["deliveries"]] == types
    assert {d["status_code"] for d in result["deliveries"]} == {200}  # every one answered
    assert status_of(session_factory, booking["id"]) == booking_status
    with session_factory() as session:
        paid = session.get(Payment, uuid.UUID(intent["payment_id"]))
        assert paid is not None and paid.status == payment_status
        events = session.execute(
            select(PaymentEvent.event_type, PaymentEvent.anomaly)
            .where(
                PaymentEvent.payment_id == paid.id,
                PaymentEvent.provider_event_id.like("evt_mock_%"),
            )
            .order_by(PaymentEvent.id)
        ).all()
    expected = {
        "success": [("captured", None)],
        "failure": [("failed", None)],
        "duplicate": [("captured", None)],  # the second delivery was a duplicate
        "out_of_order": [("captured", None), ("authorized", "OUT_OF_ORDER")],
    }
    assert [tuple(event) for event in events] == expected[outcome]


def test_the_mock_gateway_needs_a_known_transaction(
    app: FastAPI, server: str, session_factory: sessionmaker[Session]
) -> None:
    status, body = call(f"{server}/dev/mock-gateway/mock_txn_nobody/complete", {})
    assert (status, body["error"]["code"]) == (404, "NOT_FOUND")


def test_the_same_webhook_delivered_twenty_times_at_once_is_applied_once_PAY_R3(
    app: FastAPI,
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    driver = bearer(settings, create_user(session_factory))
    booking, intent = pending_booking(server, driver, session_factory, frozen_clock)
    provider: MockProvider = app.state.payment_provider
    body, headers = signed_webhook(
        provider, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    replies = all_at_once([lambda: call(f"{server}/webhooks/payments/mock", headers, body)] * 20)
    assert Counter(status for status, _ in replies) == {200: 20}
    assert Counter(reply["status"] for _, reply in replies) == {"applied": 1, "duplicate": 19}
    with session_factory() as session:
        ledger_rows = session.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.booking_id == uuid.UUID(booking["id"]))
        )
        confirmed = session.scalar(
            select(func.count())
            .select_from(BookingStatusHistory)
            .where(
                BookingStatusHistory.booking_id == uuid.UUID(booking["id"]),
                BookingStatusHistory.to_status == "CONFIRMED",
            )
        )
    assert (ledger_rows, confirmed) == (2, 1)
    assert status_of(session_factory, booking["id"]) == "CONFIRMED"


def test_parallel_refunds_never_exceed_the_captured_amount_PAY_R5(
    app: FastAPI,
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    driver = bearer(settings, create_user(session_factory))
    booking, intent = pending_booking(server, driver, session_factory, frozen_clock)
    provider: MockProvider = app.state.payment_provider
    body, headers = signed_webhook(
        provider, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    assert call(f"{server}/webhooks/payments/mock", headers, body)[0] == 200
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    amount = intent["amount_paise"]
    part = amount * 3 // 10  # three parts fit, a fourth does not
    url = f"{server}/admin/payments/{intent['payment_id']}/refund"

    def refund_task() -> Callable[[], Reply]:
        key = {"Idempotency-Key": uuid.uuid4().hex}
        return lambda: post_json(
            url, {**admin, **key}, {"amount_paise": part, "reason": "Parallel refund test"}
        )

    replies = all_at_once([refund_task() for _ in range(10)])
    assert Counter(status for status, _ in replies) == {201: 3, 409: 7}
    assert {body["error"]["code"] for status, body in replies if status == 409} == {
        "REFUND_EXCEEDS_CAPTURED"
    }
    with session_factory() as session:
        refunded = session.scalar(
            select(func.sum(Payment.amount_paise)).where(
                Payment.original_payment_id == uuid.UUID(intent["payment_id"]),
                Payment.status == "REFUNDED",
            )
        )
        original = session.get(Payment, uuid.UUID(intent["payment_id"]))
        balance = session.scalar(
            select(func.sum(LedgerEntry.amount_paise)).where(
                LedgerEntry.booking_id == uuid.UUID(booking["id"])
            )
        )
    assert refunded == 3 * part <= amount
    assert original is not None and original.status == "PARTIALLY_REFUNDED"
    assert balance == amount - 3 * part
