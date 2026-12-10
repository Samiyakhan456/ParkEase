"""The worker process starts, idles and stops cleanly (Gate 0 scope)."""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.worker import run
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]


def test_run_returns_once_stop_is_set() -> None:
    stop = threading.Event()
    worker = threading.Thread(target=run, args=(make_settings(worker_poll_seconds=0.05), stop))
    worker.start()
    time.sleep(0.2)
    stop.set()
    worker.join(timeout=2)
    assert not worker.is_alive()


def test_worker_process_exits_cleanly_on_sigterm() -> None:
    env = {**os.environ, "WORKER_POLL_SECONDS": "0.1", "ENV": "test"}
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
