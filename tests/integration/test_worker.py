"""The worker process: runs the outbox dispatcher, and stops cleanly (spec 16.2)."""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core import outbox
from app.core.config import Settings
from app.core.outbox import Event, HandlerRegistry, OutboxEvent
from app.worker import build_registry, run
from tests.conftest import make_settings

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
