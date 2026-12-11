"""Periodic jobs run by the worker beside the outbox dispatcher (reservation expiry, refund
payouts, payment reconciliation, the scheduled notices, host payouts). A run is one
transaction, committed at the end, unless the job commits as it goes (refunds and payouts do,
so that no transaction is open while a provider is called). Several workers may run the same
job: jobs claim their rows with SKIP LOCKED.

A job with a `period` (such as `weekly(...)`) runs once per period whatever the number of
workers or restarts: the first run in a period records it in `job_runs` (primary key: job and
period), and the others find it there. The record is part of the run's transaction, so a run
that fails before its first commit is tried again (DECISIONS D69).

Each run gets its own `request_id` (bound for the logs, and carried by the outbox events it
publishes) and is timed in `parkease_job_duration_seconds`."""

import time
import uuid
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import DateTime, Text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import clock
from app.core.db import Base
from app.core.logging import get_logger
from app.core.metrics import JOB_DURATION

log = get_logger("app.jobs")

Work = Callable[[Session], int]  # does one batch in the session; returns how many rows
Period = Callable[[datetime], str | None]  # the period a moment falls in; None: not due yet


class JobRun(Base):
    """One row per periodic job and period it ran in (for example `2026-W50`)."""

    __tablename__ = "job_runs"

    job: Mapped[str] = mapped_column(Text, primary_key=True)
    period: Mapped[str] = mapped_column(Text, primary_key=True)
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def weekly(weekday: int, hour: int, timezone: str) -> Period:
    """Due from `weekday` (0 = Monday) at `hour` in `timezone`, once per ISO week. A week the
    worker was down for runs when it comes back, within that week."""
    zone = ZoneInfo(timezone)

    def period(moment: datetime) -> str | None:
        local = moment.astimezone(zone)
        year, week, day = local.isocalendar()
        if (day - 1, local.hour) < (weekday, hour):
            return None
        return f"{year}-W{week:02d}"

    return period


def claim_period(session: Session, job: str, period: str) -> bool:
    """Whether this run is the job's first in `period` (and record it). No commit."""
    inserted = session.scalar(
        pg_insert(JobRun)
        .values(job=job, period=period, ran_at=clock.now())
        .on_conflict_do_nothing(index_elements=["job", "period"])
        .returning(JobRun.job)
    )
    return inserted is not None


class PeriodicJob:
    def __init__(
        self, name: str, interval_seconds: float, work: Work, *, period: Period | None = None
    ) -> None:
        self.name = name
        self.interval_seconds = interval_seconds
        self.work = work
        self.period = period
        self._next_run = 0.0

    def run_if_due(
        self,
        session_factory: sessionmaker[Session],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> int:
        """Run once if the interval has passed (and, for a job with a period, if it has not
        run in this period yet); errors are logged and retried next time."""
        now = monotonic()
        if now < self._next_run:
            return 0
        self._next_run = now + self.interval_seconds
        with structlog.contextvars.bound_contextvars(job=self.name, request_id=uuid.uuid4().hex):
            return self._run(session_factory)

    def _run(self, session_factory: sessionmaker[Session]) -> int:
        started = time.perf_counter()
        try:
            with session_factory() as session:
                if self.period is not None:
                    period = self.period(clock.now())
                    if period is None or not claim_period(session, self.name, period):
                        session.rollback()
                        return 0
                    log.info("job.period_started", period=period)
                count = self.work(session)
                session.commit()
        except Exception:  # the worker must outlive a failing job
            JOB_DURATION.labels(self.name, "failed").observe(time.perf_counter() - started)
            log.exception("job.failed")
            return 0
        JOB_DURATION.labels(self.name, "ok").observe(time.perf_counter() - started)
        return count
