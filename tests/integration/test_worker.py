"""The worker process: runs the outbox dispatcher, and stops cleanly (spec 16.2)."""

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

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


def test_default_registry_has_no_handlers_yet() -> None:
    # Gate 1 ships the dispatcher; Notification and Risk register handlers in later gates.
    assert build_registry().handlers_for("identity.user_registered") == []


def test_listing_deactivation_reaches_the_booking_module_LIST_R4() -> None:
    handlers = build_registry().handlers_for("listing.deactivated")
    assert booking_handlers._listing_deactivated in handlers  # beside the geo cache handler


def test_bookings_reach_the_access_and_payment_modules_QR_F1() -> None:
    registry = build_registry(qr_active_kid="k7")
    assert len(registry.handlers_for("booking.confirmed")) == 1  # the pass is issued
    assert len(registry.handlers_for("booking.cancelled")) == 2  # refund, and pass revoked
    assert len(registry.handlers_for("booking.completed")) == 1  # earnings released


def test_the_worker_schedules_reservation_expiry_BOOK_F10() -> None:
    jobs = build_jobs(
        make_settings(
            hold_expiry_interval_seconds=12.5,
            refund_interval_seconds=7,
            payment_reconcile_interval_seconds=45,
        )
    )
    assert [(job.name, job.interval_seconds) for job in jobs] == [
        ("booking.expire_holds", 12.5),
        ("payment.process_refunds", 7),  # spec 11.4
        ("payment.reconcile", 45),  # spec 11.3 step 7
    ]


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
    first_line = process.stdout.readline()
    assert '"event": "worker.started"' in first_line
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=5)
    assert process.returncode == 0
    assert '"event": "worker.stopping"' in output
    assert '"signal": "SIGTERM"' in output
    assert '"event": "worker.stopped"' in output
