"""The worker process: runs the outbox dispatcher, and stops cleanly (spec 16.2)."""

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import outbox
from app.core.config import Settings
from app.core.jobs import PeriodicJob
from app.core.outbox import Event, HandlerRegistry, OutboxEvent
from app.modules.booking import handlers as booking_handlers
from app.modules.booking.models import Booking
from app.worker import build_jobs, build_registry, run
from tests.conftest import make_settings
from tests.factories import create_user, insert_booking, insert_host, insert_listing

ROOT = Path(__file__).resolve().parents[2]


def test_run_dispatches_pending_events_and_returns_once_stop_is_set(
    session_factory: sessionmaker[Session], settings: Settings
) -> None:
    with session_factory() as session:
        outbox.publish(session, "test.ping", {"n": 1})
        session.commit()
    seen: list[Event] = []
    registry = HandlerRegistry()
    registry.register("test.ping", lambda _session, event: seen.append(event))

    stop = threading.Event()
    worker = threading.Thread(
        target=run,
        args=(make_settings(database_url=settings.database_url, worker_poll_seconds=0.05), stop),
        kwargs={"registry": registry},
    )
    worker.start()
    deadline = time.monotonic() + 5
    while not seen and time.monotonic() < deadline:
        time.sleep(0.02)
    stop.set()
    worker.join(timeout=5)

    assert not worker.is_alive()
    assert [event.payload for event in seen] == [{"n": 1}]
    with session_factory() as session:
        assert session.query(OutboxEvent).one().status == "DONE"


def test_events_nobody_handles_yet_have_no_handlers() -> None:
    # The Risk module (Gate 8) registers handlers for identity events.
    assert build_registry().handlers_for("identity.user_registered") == []


def test_listing_deactivation_reaches_the_booking_module_LIST_R4() -> None:
    handlers = build_registry().handlers_for("listing.deactivated")
    assert booking_handlers._listing_deactivated in handlers  # beside the geo cache handler


def test_bookings_reach_the_access_payment_and_notification_modules_QR_F1() -> None:
    registry = build_registry(qr_active_kid="k7")
    # The pass is issued; the driver and the host are told.
    assert len(registry.handlers_for("booking.confirmed")) == 2
    # Refund, pass revoked; the driver and the host are told; the risk rules count it (D71).
    assert len(registry.handlers_for("booking.cancelled")) == 4
    # Earnings released and any late fee opened; the driver is told.
    assert len(registry.handlers_for("booking.completed")) == 2
    for topic in (
        "booking.checked_in",
        "payment.failed",
        "payment.refunded",
        "payment.penalty_charged",
        "payment.penalty_failed",
        "payment.penalty_waived",
        "host.verified",
        "host.rejected",
        "listing.moderated",
        "dispute.opened",
        "dispute.resolved",
        "payout.completed",
    ):
        assert registry.handlers_for(topic), topic  # NOTIF-R1: notifications come from events
    # A settled dispute pays its refund and releases the held earnings (D67).
    assert len(registry.handlers_for("dispute.resolved")) == 2
    # A no-show's earnings are released (D75).
    assert registry.handlers_for("booking.no_show")


def test_risk_rules_hear_their_events_RISK_F1() -> None:
    registry = build_registry()
    for topic in (
        "booking.created",
        "booking.cancelled",
        "payment.failed",
        "access.denied",
        "listing.created",
        "listing.updated",
        "listing.moderated",
        "identity.refresh_token_reused",
    ):
        modules = {handler.__module__ for handler in registry.handlers_for(topic)}
        assert "app.modules.risk.handlers" in modules, topic


def test_the_worker_schedules_reservation_expiry_BOOK_F10() -> None:
    jobs = build_jobs(
        make_settings(
            hold_expiry_interval_seconds=12.5,
            refund_interval_seconds=7,
            payment_reconcile_interval_seconds=45,
            penalty_interval_seconds=20,
            notification_interval_seconds=3,
            schedule_interval_seconds=50,
            idempotency_purge_interval_seconds=900,
        )
    )
    assert [(job.name, job.interval_seconds) for job in jobs] == [
        ("booking.expire_holds", 12.5),
        ("booking.mark_no_shows", 50),  # DECISIONS D75
        ("payment.process_refunds", 7),  # spec 11.4
        ("payment.reconcile", 45),  # spec 11.3 step 7
        ("payment.collect_penalties", 20),  # spec 11.5, PEN-R6
        ("notification.send", 3),  # NOTIF-R1
        ("notification.starting_soon", 50),  # spec 8.13
        ("notification.overstays", 50),  # spec 8.13
        ("notification.weekly_digest", 50),  # spec 8.13, once a week (DECISIONS D70)
        ("earnings.weekly_payouts", 50),  # spec 8.12, once a week (DECISIONS D68)
        ("earnings.send_payouts", 50),  # spec 8.12
        ("risk.purge_signals", 900),  # DECISIONS D71
        ("idempotency.purge_expired", 900),  # spec 13, DECISIONS D38
    ]
    weekly_jobs = {job.name for job in jobs if job.period is not None}
    assert weekly_jobs == {"notification.weekly_digest", "earnings.weekly_payouts"}


def test_periodic_jobs_run_on_their_interval_and_survive_errors(
    session_factory: sessionmaker[Session],
) -> None:
    calls: list[int] = []

    def work(_session: Session) -> int:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("database hiccup")
        return 3

    job = PeriodicJob("test.job", 10, work)
    assert job.run_if_due(session_factory, monotonic=lambda: 100.0) == 3  # due at once
    assert job.run_if_due(session_factory, monotonic=lambda: 109.9) == 0  # not yet
    assert job.run_if_due(session_factory, monotonic=lambda: 110.0) == 0  # failed: logged
    assert job.run_if_due(session_factory, monotonic=lambda: 120.0) == 3  # and tried again
    assert len(calls) == 3


def test_the_running_worker_expires_lapsed_holds_AVAIL_R4(
    session_factory: sessionmaker[Session], settings: Settings, frozen_clock: datetime
) -> None:
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    start = frozen_clock + timedelta(days=1)
    lapsed = insert_booking(
        session_factory,
        spot,
        create_user(session_factory),
        start,
        start + timedelta(hours=1),
        status="PENDING",
        reserved_until=frozen_clock - timedelta(seconds=1),
    )

    def status() -> str:
        with session_factory() as session:
            booking = session.get(Booking, lapsed)
            assert booking is not None
            return booking.status

    stop = threading.Event()
    worker = threading.Thread(
        target=run,
        args=(
            make_settings(
                database_url=settings.database_url,
                worker_poll_seconds=0.05,
                hold_expiry_interval_seconds=0.05,
            ),
            stop,
        ),
    )
    worker.start()
    deadline = time.monotonic() + 5
    while status() != "EXPIRED" and time.monotonic() < deadline:
        time.sleep(0.02)
    stop.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert status() == "EXPIRED"


def test_worker_process_exits_cleanly_on_sigterm(database_url: str) -> None:
    env = {
        **os.environ,
        "WORKER_POLL_SECONDS": "0.1",
        "WORKER_METRICS_PORT": "0",  # test_observability.py covers the worker's /metrics
        "ENV": "test",
        "DATABASE_URL": database_url,
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    seen: list[str] = []
    try:
        for _ in range(5):
            seen.append(process.stdout.readline())
            if '"event": "worker.started"' in seen[-1]:
                break
        else:
            raise AssertionError("".join(seen))
    finally:
        process.send_signal(signal.SIGTERM)  # never leave a worker running on the test db
    output, _ = process.communicate(timeout=5)
    assert process.returncode == 0
    assert '"event": "worker.stopping"' in output
    assert '"signal": "SIGTERM"' in output
    assert '"event": "worker.stopped"' in output


def test_expired_idempotency_keys_are_purged_D38(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    from app.core import idempotency
    from app.core.idempotency import IdempotencyRecord

    with session_factory() as session:
        for key, expires in (("old", -1), ("edge", 0), ("live", 1)):
            session.add(
                IdempotencyRecord(
                    scope="booking.create:test",
                    key=f"key-{key}-0000",
                    request_hash="hash",
                    response_code=201,
                    response_body={},
                    expires_at=frozen_clock + timedelta(seconds=expires),
                )
            )
        session.commit()
    with session_factory() as session:
        assert idempotency.purge_expired(session, batch=1) == 1  # a batch at a time
        session.commit()
    with session_factory() as session:
        assert idempotency.purge_expired(session) == 1
        assert idempotency.purge_expired(session) == 0
        session.commit()
        left = session.scalars(select(IdempotencyRecord.key)).all()
    assert left == ["key-live-0000"]
