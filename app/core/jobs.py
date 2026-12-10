"""Periodic jobs run by the worker beside the outbox dispatcher (reservation expiry, refund
payouts, payment reconciliation; the scheduled jobs of Gate 7 join them). A run is one
transaction, committed at the end, unless the job commits as it goes (refunds do, so that no
transaction is open while a provider is called). Several workers may run the same job: jobs
claim their rows with SKIP LOCKED."""

import time
from collections.abc import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.core.logging import get_logger

log = get_logger("app.jobs")

Work = Callable[[Session], int]  # does one batch in the session; returns how many rows


class PeriodicJob:
    def __init__(self, name: str, interval_seconds: float, work: Work) -> None:
        self.name = name
        self.interval_seconds = interval_seconds
        self.work = work
        self._next_run = 0.0

    def run_if_due(
        self,
        session_factory: sessionmaker[Session],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> int:
        """Run once if the interval has passed; errors are logged and retried next time."""
        now = monotonic()
        if now < self._next_run:
            return 0
        self._next_run = now + self.interval_seconds
        try:
            with session_factory() as session:
                count = self.work(session)
                session.commit()
        except Exception:  # the worker must outlive a failing job
            log.exception("job.failed", job=self.name)
            return 0
        return count
