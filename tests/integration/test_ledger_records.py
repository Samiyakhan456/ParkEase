"""The stored ledger and payment history (PAY-R5, PAY-R6) against real PostgreSQL: whatever
sequence of refunds admins attempt, the ledger of a booking always equals what was captured
minus what was refunded, no account goes below zero, and the financial history cannot be
edited or deleted."""

import uuid
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.payment.models import LedgerEntry, Payment
from tests.factories import bearer, create_user, insert_host, insert_listing, paid_booking, window

LAT, LNG = 19.0596, 72.8295


@hypothesis_settings(
    max_examples=15,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(parts=st.lists(st.integers(min_value=1, max_value=12_000), min_size=1, max_size=5))
def test_the_stored_ledger_always_balances_PAY_R5_PAY_R6(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    parts: list[int],
) -> None:
    # Each example gets its own listing, driver and admin: the database is not emptied between
    # examples, and per-user rate limits must not interfere.
    driver = bearer(settings, create_user(session_factory))
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    spot = insert_listing(session_factory, insert_host(session_factory), LAT, LNG)
    booking, intent = paid_booking(client, driver, spot, *window(frozen_clock))
    amount = intent["amount_paise"]
    accepted = 0
    for part in parts:
        response = client.post(
            f"/api/v1/admin/payments/{intent['payment_id']}/refund",
            headers={**admin, "Idempotency-Key": uuid.uuid4().hex},
            json={"amount_paise": part, "reason": "Property test"},
        )
        if accepted + part <= amount and accepted < amount:
            assert response.status_code == 201, response.text
            accepted += part
        else:
            assert response.status_code == 409, response.text
    with session_factory() as session:
        entries: list[Any] = list(
            session.execute(
                select(LedgerEntry.account, LedgerEntry.amount_paise).where(
                    LedgerEntry.booking_id == uuid.UUID(booking["id"])
                )
            ).all()
        )
        original = session.get(Payment, uuid.UUID(intent["payment_id"]))
    assert sum(amount_paise for _, amount_paise in entries) == amount - accepted
    by_account: dict[str, int] = {}
    for account, amount_paise in entries:
        by_account[account] = by_account.get(account, 0) + amount_paise
    assert all(balance >= 0 for balance in by_account.values()), by_account
    assert original is not None
    expected = (
        "CAPTURED" if accepted == 0 else "REFUNDED" if accepted == amount else "PARTIALLY_REFUNDED"
    )
    assert original.status == expected


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE payment_events SET anomaly = 'EDITED'",
        "DELETE FROM payment_events",
        "UPDATE ledger_entries SET amount_paise = 1",
        "DELETE FROM ledger_entries",
    ],
)
def test_financial_history_is_append_only_PAY_R6(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    statement: str,
) -> None:
    driver = bearer(settings, create_user(session_factory))
    spot = insert_listing(session_factory, insert_host(session_factory), LAT, LNG)
    paid_booking(client, driver, spot, *window(frozen_clock))
    with session_factory() as session, pytest.raises(DBAPIError, match="append-only"):
        session.execute(text(statement))
