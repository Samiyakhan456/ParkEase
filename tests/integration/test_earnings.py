"""Host earnings and payouts (spec 8.12: EARN-F1..F8, EARN-R1..R4) against real PostgreSQL:
only completed bookings without an open dispute are paid; a payout reaches the minimum, moves
HOST_AVAILABLE to HOST_PAID once per booking amount, nets refunds taken after an earlier
payout, survives a failed or interrupted transfer, and never pays twice; the host sees their
figures and payouts; the weekly job runs once per week."""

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
from app.core.config import Settings
from app.core.jobs import JobRun, PeriodicJob, weekly
from app.core.outbox import OutboxDispatcher
from app.core.platform_config import PlatformConfigEntry
from app.modules.booking import service as booking_service
from app.modules.earnings import service as earnings_service
from app.modules.earnings.models import Payout, PayoutItem
from app.modules.earnings.providers import MockPayoutProvider
from app.modules.host.models import Host
from app.modules.notification import service as notification_service
from app.modules.notification.models import Notification
from app.modules.payment import ledger
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry, Payment
from app.modules.payment.providers.base import ProviderError, ProviderRefund
from app.modules.payment.providers.mock import MockProvider
from app.worker import build_registry
from tests.factories import (
    bearer,
    create_user,
    generic_plan_sessions,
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
def driver(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory))


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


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
def host(settings: Settings, host_user_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, host_user_id)


@pytest.fixture
def spot(session_factory: sessionmaker[Session], host_id: uuid.UUID) -> uuid.UUID:
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement", capacity=5)


@pytest.fixture
def key(session_factory: sessionmaker[Session], spot: uuid.UUID) -> str:
    return scanner_key(session_factory, spot)


@pytest.fixture
def payouts(client: TestClient) -> MockPayoutProvider:
    app: FastAPI = client.app  # type: ignore[assignment]
    return app.state.payout_provider  # type: ignore[no-any-return]


@pytest.fixture
def provider(client: TestClient) -> MockProvider:
    app: FastAPI = client.app  # type: ignore[assignment]
    return app.state.payment_provider  # type: ignore[no-any-return]


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def booked(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
) -> tuple[str, str, datetime, datetime]:
    """A paid booking starting in an hour: (id, pass token, start, end)."""
    start = clock.now() + timedelta(hours=1)
    end = start + timedelta(hours=2)
    booking, _ = paid_booking(client, driver, spot, start, end)
    run_outbox(session_factory)
    return str(booking["id"]), qr_token(client, driver, booking["id"]), start, end


def completed(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    spot: uuid.UUID,
    key: str,
) -> str:
    """A paid booking the driver entered and left on time; the clock ends after its end."""
    booking_id, token, start, end = booked(client, session_factory, driver, spot)
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"] is True
    clock.freeze(end)
    assert scan(client, key, token, "EXIT")["access_granted"] is True
    run_outbox(session_factory)  # earnings released
    clock.freeze(end + timedelta(minutes=1))
    return booking_id


def process(client: TestClient, admin: dict[str, str], key: str | None = None) -> Any:
    headers = {**admin, "Idempotency-Key": key or f"run-{uuid.uuid4().hex}"}
    return client.post(f"{API}/admin/payouts/process", headers=headers)


def balance(session_factory: sessionmaker[Session], account: str) -> int:
    with session_factory() as session:
        return int(
            session.scalar(
                select(func.coalesce(func.sum(LedgerEntry.amount_paise), 0)).where(
                    LedgerEntry.account == account
                )
            )
            or 0
        )


def all_payouts(session_factory: sessionmaker[Session]) -> list[Payout]:
    with session_factory() as session:
        return list(session.scalars(select(Payout).order_by(Payout.created_at, Payout.id)))


def items_of(session_factory: sessionmaker[Session], payout_id: uuid.UUID) -> dict[str, int]:
    with session_factory() as session:
        rows = session.execute(
            select(PayoutItem.booking_id, PayoutItem.amount_paise).where(
                PayoutItem.payout_id == payout_id
            )
        ).all()
    return {str(booking): amount for booking, amount in rows}


def captured(session_factory: sessionmaker[Session], booking_id: str) -> Payment:
    with session_factory() as session:
        payment = session.scalars(
            select(Payment).where(
                Payment.booking_id == uuid.UUID(booking_id), Payment.payment_type == "BOOKING"
            )
        ).one()
        session.expunge(payment)
        return payment


def set_minimum(session_factory: sessionmaker[Session], paise: int) -> None:
    with session_factory() as session:
        session.merge(PlatformConfigEntry(key="min_payout_paise", value=paise))
        session.commit()


@pytest.fixture(autouse=True)
def low_minimum(session_factory: sessionmaker[Session]) -> None:
    """One test booking earns the host Rs 90; the default minimum is Rs 100."""
    set_minimum(session_factory, 1_000)


# ---------- paying out (EARN-R1, EARN-R3) ----------


def test_a_completed_booking_is_paid_out_once_EARN_R1_R3(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host: dict[str, str],
    host_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    payouts: MockPayoutProvider,
    frozen_clock: datetime,
) -> None:
    booking_id = completed(client, session_factory, driver, spot, key)
    amount = captured(session_factory, booking_id).amount_paise
    commission = amount * 1000 // 10_000
    available = balance(session_factory, ledger.host_available(host_id))
    assert available == amount - commission

    run = process(client, admin, "weekly-run-0001")
    assert run.status_code == 200, run.text
    assert run.json() == {"created": 1, "completed": 1, "failed": 0}
    (payout,) = all_payouts(session_factory)
    assert payout.status == "COMPLETED"
    assert payout.host_id == host_id
    assert (payout.gross_paise, payout.commission_paise, payout.refunds_paise) == (
        amount,
        commission,
        0,
    )
    assert (payout.penalty_share_paise, payout.net_paise) == (0, available)
    assert payout.provider_reference is not None
    assert payout.provider_reference.startswith("mock_po_")
    assert payout.period_start is None
    assert payout.period_end == clock.now()
    assert items_of(session_factory, payout.id) == {booking_id: available}
    assert balance(session_factory, ledger.host_available(host_id)) == 0
    assert balance(session_factory, ledger.host_paid(host_id)) == available
    assert list(payouts.transfers) == [f"payout:{payout.id}"]

    # The same key replays the answer; another run finds nothing left to pay.
    again = process(client, admin, "weekly-run-0001")
    assert again.json() == {"created": 1, "completed": 1, "failed": 0}
    assert process(client, admin).json() == {"created": 0, "completed": 0, "failed": 0}
    assert len(all_payouts(session_factory)) == 1
    assert process(client, {**admin}, "short").status_code in (400, 422)
    missing = client.post(f"{API}/admin/payouts/process", headers=admin)
    assert missing.status_code in (400, 422)
    with session_factory() as session:
        audits = session.scalars(
            select(AuditLog.action).where(AuditLog.entity_type == "payout_run")
        ).all()
    assert audits == ["payout.process", "payout.process"]

    run_outbox(session_factory)
    with session_factory() as session:
        notices = session.execute(
            select(Notification.channel, Notification.payload).where(
                Notification.user_id == host_user_id, Notification.type == "payout_processed"
            )
        ).all()
    assert {channel for channel, _ in notices} == {"IN_APP", "EMAIL"}
    assert notices[0][1]["net_paise"] == available

    mine = client.get(f"{API}/hosts/me/payouts", headers=host).json()
    assert [item["id"] for item in mine["items"]] == [str(payout.id)]
    assert mine["items"][0]["items"] == [{"booking_id": booking_id, "amount_paise": available}]
    assert mine["items"][0]["net_paise"] == available
    every = client.get(f"{API}/admin/payouts", headers=admin).json()
    assert [item["host_id"] for item in every["items"]] == [str(host_id)]
    filtered = client.get(f"{API}/admin/payouts", headers=admin, params={"status": "FAILED"}).json()
    assert filtered["items"] == []
    assert client.get(f"{API}/admin/payouts", headers=driver).status_code == 403
    assert process(client, driver).status_code == 403
    assert client.get(f"{API}/hosts/me/payouts", headers=driver).status_code == 403


def test_only_completed_bookings_without_an_open_dispute_are_paid_EARN_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    upcoming, *_ = booked(client, session_factory, driver, spot)  # paid, not completed
    disputed = completed(client, session_factory, driver, spot, key)
    opened = client.post(
        f"{API}/bookings/{disputed}/disputes", headers=driver, json={"reason": REASON}
    )
    assert opened.status_code == 201
    assert process(client, admin).json()["created"] == 0
    assert all_payouts(session_factory) == []

    paid = completed(client, session_factory, driver, spot, key)
    assert process(client, admin).json()["created"] == 1
    (payout,) = all_payouts(session_factory)
    assert set(items_of(session_factory, payout.id)) == {paid}  # not upcoming, not disputed
    assert upcoming not in items_of(session_factory, payout.id)


def test_a_payout_waits_until_it_reaches_the_minimum(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    first = completed(client, session_factory, driver, spot, key)
    one = balance(session_factory, ledger.host_available(host_id))
    set_minimum(session_factory, one + 1)
    assert process(client, admin).json()["created"] == 0
    second = completed(client, session_factory, driver, spot, key)
    assert process(client, admin).json()["created"] == 1
    (payout,) = all_payouts(session_factory)
    assert set(items_of(session_factory, payout.id)) == {first, second}


def test_a_suspended_hosts_money_waits(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    completed(client, session_factory, driver, spot, key)
    with session_factory() as session:
        host = session.get(Host, host_id)
        assert host is not None
        host.verification_status = "SUSPENDED"
        session.commit()
    assert process(client, admin).json()["created"] == 0


def test_a_refund_after_a_payout_is_netted_from_the_next_one_EARN_R4(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    first = completed(client, session_factory, driver, spot, key)
    process(client, admin)
    payment = captured(session_factory, first)
    refund = client.post(
        f"{API}/admin/payments/{payment.id}/refund",
        headers={**admin, "Idempotency-Key": f"refund-{uuid.uuid4().hex}"},
        json={"amount_paise": 2_000, "reason": "Goodwill after the dispute"},
    )
    assert refund.status_code == 201, refund.text
    owed = balance(session_factory, ledger.host_available(host_id))
    assert owed == -1_800  # the host's 90% of the refund, taken after the payout

    second = completed(client, session_factory, driver, spot, key)
    second_share = balance(session_factory, ledger.host_available(host_id)) - owed
    assert process(client, admin).json()["created"] == 1
    latest = all_payouts(session_factory)[-1]
    assert items_of(session_factory, latest.id) == {first: -1_800, second: second_share}
    assert latest.net_paise == second_share - 1_800
    assert latest.refunds_paise == 2_000
    assert latest.gross_paise == captured(session_factory, second).amount_paise
    net = (
        latest.gross_paise
        - latest.commission_paise
        - latest.refunds_paise
        + latest.penalty_share_paise
    )
    assert net == latest.net_paise  # the breakdown adds up (EARN-R3)
    assert balance(session_factory, ledger.host_available(host_id)) == 0


def test_a_refused_transfer_leaves_the_money_for_the_next_payout(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    payouts: MockPayoutProvider,
    frozen_clock: datetime,
) -> None:
    completed(client, session_factory, driver, spot, key)
    available = balance(session_factory, ledger.host_available(host_id))
    payouts.fail = True
    assert process(client, admin).json() == {"created": 1, "completed": 0, "failed": 1}
    (failed,) = all_payouts(session_factory)
    assert (failed.status, failed.failure_reason) == ("FAILED", "mock_payout_failed")
    assert balance(session_factory, ledger.host_available(host_id)) == available
    assert balance(session_factory, ledger.host_paid(host_id)) == 0

    payouts.fail = False
    assert process(client, admin).json() == {"created": 1, "completed": 1, "failed": 0}
    statuses = sorted(payout.status for payout in all_payouts(session_factory))
    assert statuses == ["COMPLETED", "FAILED"]
    assert balance(session_factory, ledger.host_paid(host_id)) == available


def test_a_payout_whose_worker_died_is_sent_again_with_the_same_key(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    completed(client, session_factory, driver, spot, key)
    payouts = MockPayoutProvider()
    with session_factory() as session:
        payout_id = earnings_service.claim_payout(session, host_id, 1)
        assert payout_id is not None
        # The worker takes it and dies before the provider answers.
        assert len(earnings_service._claim_sends(session, batch=10)) == 1
        assert earnings_service.send_due(session, payouts).completed == 0  # leased
    clock.advance(earnings_service.PAYOUT_LEASE + timedelta(seconds=1))
    with session_factory() as session:
        payouts.transfer(
            host_id=host_id, amount_paise=1, idempotency_key=f"payout:{payout_id}"
        )  # the dead worker's call reached the provider
        assert earnings_service.send_due(session, payouts).completed == 1
    (payout,) = all_payouts(session_factory)
    assert (payout.status, payout.attempts) == ("COMPLETED", 2)
    assert list(payouts.transfers) == [f"payout:{payout_id}"]  # one transfer


def test_payout_claims_work_when_postgres_plans_them_generically_EARN_R3(
    client: TestClient,
    database_url: str,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    """A long-running worker's connection prepares its statements and PostgreSQL may plan
    them generically: the partial-index upsert must still match then (found by the Gate 8b
    load test). Forced here on the first run."""
    completed(client, session_factory, driver, spot, key)
    with generic_plan_sessions(database_url) as sessions:
        with sessions() as session:
            assert earnings_service.claim_payout(session, host_id, 1) is not None
        with sessions() as session:
            assert earnings_service.claim_payout(session, host_id, 1) is None
    assert len(all_payouts(session_factory)) == 1


def test_payout_runs_at_the_same_time_pay_once(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    completed(client, session_factory, driver, spot, key)
    available = balance(session_factory, ledger.host_available(host_id))
    provider = MockPayoutProvider()
    barrier = threading.Barrier(4)

    def run() -> None:
        with session_factory() as session:
            barrier.wait()
            earnings_service.process_payouts(session, provider)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    (payout,) = all_payouts(session_factory)
    assert payout.status == "COMPLETED"
    assert balance(session_factory, ledger.host_paid(host_id)) == available
    assert balance(session_factory, ledger.host_available(host_id)) == 0


# ---------- the host's figures (EARN-F1..F8) ----------


def test_the_hosts_earnings_report_EARN_F1_F6(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    upcoming, *_ = booked(client, session_factory, driver, spot)
    paid = completed(client, session_factory, driver, spot, key)
    process(client, admin)
    held = completed(client, session_factory, driver, spot, key)
    client.post(f"{API}/bookings/{held}/disputes", headers=driver, json={"reason": REASON})
    available = completed(client, session_factory, driver, spot, key)
    amounts = {b: captured(session_factory, b).amount_paise for b in (upcoming, paid, held)}
    share = {b: amount - amount // 10 for b, amount in amounts.items()}

    report = client.get(f"{API}/hosts/me/earnings", headers=host)
    assert report.status_code == 200, report.text
    body = report.json()
    assert set(body) >= {"from", "to", "totals", "balances", "bookings"}
    states = {item["booking_id"]: item["state"] for item in body["bookings"]}
    assert states == {upcoming: "PENDING", paid: "PAID", held: "HELD", available: "AVAILABLE"}
    gross = sum(captured(session_factory, b).amount_paise for b in states)
    assert body["totals"]["gross_paise"] == gross
    commission = sum(captured(session_factory, b).amount_paise // 10 for b in states)
    assert body["totals"]["commission_paise"] == commission
    assert body["totals"]["net_paise"] == (
        body["totals"]["gross_paise"]
        - body["totals"]["commission_paise"]
        - body["totals"]["refunds_paise"]
        + body["totals"]["penalty_share_paise"]
    )
    balances = body["balances"]
    assert balances["pending_paise"] == share[upcoming]
    assert balances["held_paise"] == share[held]
    assert balances["paid_paise"] == share[paid]
    assert (
        balances["available_paise"]
        == balance(session_factory, ledger.host_available(host_id)) - share[held]
    )
    assert balances["min_payout_paise"] == 1_000
    first = body["bookings"][0]
    assert first["listing_title"] == "Bandra basement"
    assert body["total"] == 4

    paged = client.get(f"{API}/hosts/me/earnings", headers=host, params={"limit": 1, "offset": 1})
    assert len(paged.json()["bookings"]) == 1
    later = (clock.now() + timedelta(days=1)).isoformat()
    empty = client.get(
        f"{API}/hosts/me/earnings",
        headers=host,
        params={"from": later, "to": (clock.now() + timedelta(days=2)).isoformat()},
    ).json()
    assert (empty["total"], empty["totals"]["gross_paise"]) == (0, 0)
    assert empty["balances"]["paid_paise"] == share[paid]  # balances are as they stand now
    backwards = client.get(
        f"{API}/hosts/me/earnings",
        headers=host,
        params={"from": later, "to": clock.now().isoformat()},
    )
    assert backwards.status_code == 422
    assert client.get(f"{API}/hosts/me/earnings", headers=driver).status_code == 403


# ---------- bookings that ended without a stay (DECISIONS D75) ----------


def host_share(session_factory: sessionmaker[Session], booking_id: str) -> int:
    amount = captured(session_factory, booking_id).amount_paise
    return amount - ledger.commission(amount, 1000)


def host_part_of_refund(
    session_factory: sessionmaker[Session], booking_id: str, refund: int
) -> int:
    amount = captured(session_factory, booking_id).amount_paise
    entries = ledger.refund(
        amount_paise=amount,
        commission_bps=1000,
        refunded_before_paise=0,
        refund_paise=refund,
        host_id=uuid.uuid4(),
        completed=False,
    )
    return -sum(entry.amount_paise for entry in entries if entry.account.startswith("HOST_"))


def pay_refunds(session_factory: sessionmaker[Session], provider: MockProvider) -> int:
    with session_factory() as session:
        return payment_service.process_refunds(session, provider)


def mark_no_shows(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        count = booking_service.mark_no_shows(session)
        session.commit()
        return count


def test_a_cancelled_bookings_kept_share_is_paid_once_its_refund_is_paid_EARN_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    booking_id, _, _, _ = booked(client, session_factory, driver, spot)  # starts in an hour
    cancelled = client.post(f"{API}/bookings/{booking_id}/cancel", headers=driver)
    refund = cancelled.json()["refund_paise"]
    assert refund == captured(session_factory, booking_id).amount_paise // 2  # 50% this late
    run_outbox(session_factory)
    assert balance(session_factory, ledger.host_available(host_id)) == 0  # refund on its way

    assert pay_refunds(session_factory, provider) == 1
    kept = host_share(session_factory, booking_id) - host_part_of_refund(
        session_factory, booking_id, refund
    )
    assert kept > 0
    assert balance(session_factory, ledger.host_pending(host_id)) == 0
    assert balance(session_factory, ledger.host_available(host_id)) == kept
    run_outbox(session_factory)  # nothing is released twice
    assert balance(session_factory, ledger.host_available(host_id)) == kept

    assert process(client, admin).json() == {"created": 1, "completed": 1, "failed": 0}
    (payout,) = all_payouts(session_factory)
    assert items_of(session_factory, payout.id) == {booking_id: kept}


def test_a_cancellation_that_refunds_nothing_releases_the_share_at_once_EARN_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id, _, start, _ = booked(client, session_factory, driver, spot)
    clock.freeze(start + timedelta(minutes=10))  # after the start: no refund
    cancelled = client.post(f"{API}/bookings/{booking_id}/cancel", headers=driver)
    assert cancelled.json()["refund_paise"] == 0
    run_outbox(session_factory)
    assert balance(session_factory, ledger.host_available(host_id)) == host_share(
        session_factory, booking_id
    )


class RefundsDown(MockProvider):
    def refund(self, **_: Any) -> ProviderRefund:
        raise ProviderError("provider down")


def test_a_refund_that_fails_for_good_no_longer_holds_the_share(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    booking_id, _, _, _ = booked(client, session_factory, driver, spot)
    client.post(f"{API}/bookings/{booking_id}/cancel", headers=driver)
    run_outbox(session_factory)
    with session_factory() as session:
        refund = session.scalars(
            select(Payment).where(
                Payment.booking_id == uuid.UUID(booking_id), Payment.payment_type == "REFUND"
            )
        ).one()
        refund.retry_count = payment_service.MAX_REFUND_ATTEMPTS  # the last attempt is next
        session.commit()
    down = RefundsDown(webhook_secret="unused")
    assert pay_refunds(session_factory, down) == 0
    assert balance(session_factory, ledger.host_available(host_id)) == host_share(
        session_factory, booking_id
    )  # an admin settles the failed refund; a later one is netted from the next payout


def fresh_admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    """An admin token issued now (after the clock moved past the fixtures' tokens)."""
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


def test_a_no_show_is_paid_once_its_pass_expires_EARN_R1(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    booking_id, _, _, end = booked(client, session_factory, driver, spot)
    expires = end + timedelta(hours=24)  # the snapshot's exit allowance
    clock.freeze(expires - timedelta(minutes=1))
    assert mark_no_shows(session_factory) == 0
    clock.freeze(expires)
    assert mark_no_shows(session_factory) == 1
    assert mark_no_shows(session_factory) == 0  # once
    run_outbox(session_factory)
    share = host_share(session_factory, booking_id)
    assert balance(session_factory, ledger.host_available(host_id)) == share
    with session_factory() as session:
        terms = booking_service.payment_terms(session, uuid.UUID(booking_id))
    assert (terms.status, terms.no_show) == ("CONFIRMED", True)  # no no-show status in the spec

    assert process(client, fresh_admin(settings, session_factory)).json()["completed"] == 1
    (payout,) = all_payouts(session_factory)
    assert items_of(session_factory, payout.id) == {booking_id: share}


def test_a_disputed_no_show_waits_for_the_dispute_and_its_refund_EARN_R1_R4(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    provider: MockProvider,
    frozen_clock: datetime,
) -> None:
    booking_id, _, _, end = booked(client, session_factory, driver, spot)
    opened = client.post(
        f"{API}/bookings/{booking_id}/disputes", headers=driver, json={"reason": REASON}
    )
    assert opened.status_code == 201, opened.text
    clock.freeze(end + timedelta(hours=24))
    assert mark_no_shows(session_factory) == 1
    run_outbox(session_factory)
    assert balance(session_factory, ledger.host_available(host_id)) == 0  # held

    settled = client.patch(
        f"{API}/admin/disputes/{opened.json()['id']}",
        headers=fresh_admin(settings, session_factory),
        json={
            "status": "RESOLVED",
            "resolution": "Refund for the closed barrier.",
            "refund_paise": 1000,
        },
    )
    assert settled.status_code == 200, settled.text
    run_outbox(session_factory)
    assert balance(session_factory, ledger.host_available(host_id)) == 0  # refund on its way
    assert pay_refunds(session_factory, provider) == 1
    assert balance(session_factory, ledger.host_available(host_id)) == host_share(
        session_factory, booking_id
    ) - host_part_of_refund(session_factory, booking_id, 1000)


# ---------- commission rates (EARN-R2) ----------


def commission_of(session_factory: sessionmaker[Session], booking_id: str) -> int:
    with session_factory() as session:
        return int(
            session.scalar(
                select(LedgerEntry.amount_paise).where(
                    LedgerEntry.booking_id == uuid.UUID(booking_id),
                    LedgerEntry.account == ledger.PLATFORM_COMMISSION,
                )
            )
            or 0
        )


def test_commission_is_the_hosts_own_rate_or_the_platform_default_EARN_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    admin: dict[str, str],
    host: dict[str, str],
    host_id: uuid.UUID,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    url = f"{API}/admin/hosts/{host_id}/commission"
    default = client.put(
        f"{API}/admin/config", headers=admin, json={"values": {"commission_bps_default": 1500}}
    )
    assert default.status_code == 200, default.text

    first, _, _, _ = booked(client, session_factory, driver, spot)  # the platform default
    amount = captured(session_factory, first).amount_paise
    assert commission_of(session_factory, first) == ledger.commission(amount, 1500)

    own = client.put(url, headers=admin, json={"commission_bps": 500, "reason": "Launch partner"})
    assert own.status_code == 200, own.text
    assert own.json()["commission_bps"] == 500
    clock.freeze(frozen_clock + timedelta(hours=4))  # past the first booking
    second, _, _, _ = booked(client, session_factory, driver, spot)
    assert commission_of(session_factory, second) == ledger.commission(amount, 500)
    assert commission_of(session_factory, first) == ledger.commission(amount, 1500)  # kept

    again = client.put(url, headers=admin, json={"commission_bps": 500, "reason": "Same again"})
    assert again.status_code == 200
    back = client.put(url, headers=admin, json={"commission_bps": None, "reason": "Ended"})
    assert back.json()["commission_bps"] is None
    clock.freeze(frozen_clock + timedelta(hours=8))
    third, _, _, _ = booked(client, session_factory, driver, spot)
    assert commission_of(session_factory, third) == ledger.commission(amount, 1500)

    with session_factory() as session:
        rows = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "host.commission_set")
            .order_by(AuditLog.created_at, AuditLog.id)
        ).all()
        assert [(row.before, row.after) for row in rows] == [
            ({"commission_bps": None}, {"commission_bps": 500, "reason": "Launch partner"}),
            ({"commission_bps": 500}, {"commission_bps": None, "reason": "Ended"}),
        ]

    for body in (
        {"commission_bps": 10_001, "reason": "Too much"},
        {"commission_bps": -1, "reason": "Negative"},
        {"reason": "No rate given"},
        {"commission_bps": 500},
    ):
        assert client.put(url, headers=admin, json=body).status_code == 422, body
    assert (
        client.put(url, headers=host, json={"commission_bps": 0, "reason": "Mine"}).status_code
        == 403
    )
    missing = client.put(
        f"{API}/admin/hosts/{uuid.uuid4()}/commission",
        headers=admin,
        json={"commission_bps": 0, "reason": "Nobody"},
    )
    assert missing.status_code == 404


# ---------- the weekly job ----------


def test_weekly_jobs_run_once_a_week_after_their_hour() -> None:
    period = weekly(0, 10, "Asia/Kolkata")
    monday_0929_ist = datetime(2026, 12, 14, 3, 59, tzinfo=UTC)  # 09:29 India time
    assert period(monday_0929_ist) is None
    assert period(monday_0929_ist + timedelta(minutes=31)) == "2026-W51"  # 10:00
    assert period(datetime(2026, 12, 20, 18, 29, tzinfo=UTC)) == "2026-W51"  # Sunday 23:59
    assert period(datetime(2026, 12, 20, 18, 30, tzinfo=UTC)) is None  # Monday 00:00
    assert period(datetime(2027, 1, 4, 5, tzinfo=UTC)) == "2027-W01"


def test_a_weekly_job_runs_once_per_week_whatever_the_workers(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    runs: list[str] = []

    def work(session: Session) -> int:
        runs.append("ran")
        return 1

    period = weekly(0, 10, "Asia/Kolkata")
    clock.freeze(datetime(2026, 12, 14, 4, 0, tzinfo=UTC))  # Monday 09:30 India time
    workers = [PeriodicJob("test.weekly", 0, work, period=period) for _ in range(2)]
    ticks = iter(range(1, 100))
    assert sum(job.run_if_due(session_factory, lambda: next(ticks)) for job in workers) == 0
    clock.advance(timedelta(hours=1))  # 10:30
    assert sum(job.run_if_due(session_factory, lambda: next(ticks)) for job in workers) == 1
    clock.advance(timedelta(days=2))
    assert sum(job.run_if_due(session_factory, lambda: next(ticks)) for job in workers) == 0
    clock.advance(timedelta(days=5))  # the next Monday, 10:30
    assert sum(job.run_if_due(session_factory, lambda: next(ticks)) for job in workers) == 1
    assert runs == ["ran", "ran"]
    with session_factory() as session:
        assert session.scalars(select(JobRun.period).order_by(JobRun.period)).all() == [
            "2026-W51",
            "2026-W52",
        ]

    def broken(session: Session) -> int:
        raise RuntimeError("boom")

    failing = PeriodicJob("test.broken", 0, broken, period=period)
    assert failing.run_if_due(session_factory, lambda: next(ticks)) == 0
    with session_factory() as session:  # a run that failed is not recorded: it runs again
        assert session.get(JobRun, ("test.broken", "2026-W52")) is None


def test_the_weekly_digest_tells_active_hosts_how_their_week_went(
    client: TestClient,
    session_factory: sessionmaker[Session],
    driver: dict[str, str],
    host_id: uuid.UUID,
    host_user_id: uuid.UUID,
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    quiet_host = insert_host(session_factory)
    insert_listing(session_factory, quiet_host, LAT, LNG, title="Empty lot")
    booking_id = completed(client, session_factory, driver, spot, key)
    review = client.post(f"{API}/bookings/{booking_id}/review", headers=driver, json={"rating": 4})
    assert review.status_code == 201, review.text
    share = balance(session_factory, ledger.host_available(host_id))

    with session_factory() as session:
        assert notification_service.weekly_digest(session) == 2  # in-app and email
        session.commit()
        assert notification_service.weekly_digest(session) == 0  # once a week
        session.commit()
    with session_factory() as session:
        rows = session.execute(
            select(Notification.user_id, Notification.channel, Notification.payload).where(
                Notification.type == "host_weekly_digest"
            )
        ).all()
    assert {(user, channel) for user, channel, _ in rows} == {
        (host_user_id, "IN_APP"),
        (host_user_id, "EMAIL"),
    }
    payload = rows[0][2]
    assert (payload["bookings"], payload["net_paise"], payload["new_reviews"]) == (1, share, 1)
    assert (payload["rating"], payload["rating_before"]) == ("4.00", None)
