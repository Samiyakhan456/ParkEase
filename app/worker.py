"""Worker process: `python -m app.worker`.

Gate 0 provides the process itself: it starts, idles and stops cleanly on SIGTERM/SIGINT.
The outbox dispatcher, reservation expiry and scheduled jobs are added from Gate 1 (spec
section 4: one worker process, safe to run in several instances with SKIP LOCKED).
"""

import signal
import threading
from types import FrameType

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger

log = get_logger("app.worker")


def run(settings: Settings, stop: threading.Event) -> None:
    log.info("worker.started", env=settings.env, poll_seconds=settings.worker_poll_seconds)
    while not stop.wait(settings.worker_poll_seconds):
        pass  # Jobs run here from Gate 1.
    log.info("worker.stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        log.info("worker.stopping", signal=signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    run(settings, stop)


if __name__ == "__main__":
    main()
