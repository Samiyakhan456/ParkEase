"""Transactional outbox (spec 6.4).

Producers call `publish()` inside the transaction that changes state, so the event exists if
and only if the change committed. The worker's `OutboxDispatcher` claims pending events with
`SELECT ... FOR UPDATE SKIP LOCKED` (several workers never take the same event), runs the
handlers registered for the topic, and marks the event DONE. A failing handler is retried with
exponential backoff; after `max_attempts` the event is marked FAILED and left for inspection.

Handlers run in the same transaction as the DONE mark, so their database writes happen exactly
once. Handlers MUST still be idempotent: one that calls an external provider (email, SMS) can
repeat that call if the transaction fails after the call. Payloads carry ids, never secrets or
personal data.

Each event keeps the `request_id` of the request (or job run) that published it, and the
dispatcher binds it to its log lines and to the events its handlers publish, so one id follows
a change from the API through the worker (spec 16.4). Timings go to
`parkease_outbox_event_duration_seconds`; `measure_lag` sets the lag gauges.

`EventBus` is the producer-side interface, so a Kafka adapter can replace the table later.
"""

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol

import structlog
from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Text, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.core import clock
from app.core.db import Base
from app.core.logging import get_logger
from app.core.metrics import OUTBOX_DUE, OUTBOX_EVENTS, OUTBOX_LAG

log = get_logger("app.outbox")

OutboxStatus = Literal["PENDING", "DONE", "FAILED"]


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'DONE', 'FAILED')", name="status"),
        Index(
            "outbox_pending_idx",
            "available_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # bigserial
    topic: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, server_default="PENDING", default="PENDING")
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    request_id: Mapped[str | None] = mapped_column(Text)


def current_request_id() -> str | None:
    """The request (or job run) being served, as bound for the logs."""
    value = structlog.contextvars.get_contextvars().get("request_id")
    return str(value) if value is not None else None


class EventBus(Protocol):
    def publish(self, session: Session, topic: str, payload: dict[str, Any]) -> None: ...


def publish(
    session: Session,
    topic: str,
    payload: dict[str, Any],
    *,
    available_at: datetime | None = None,
) -> None:
    """Add an event to the caller's transaction."""
    session.add(
        OutboxEvent(
            topic=topic,
            payload=payload,
            available_at=available_at or clock.now(),
            request_id=current_request_id(),
        )
    )


class OutboxEventBus:
    """The default `EventBus`: the outbox table."""

    def publish(self, session: Session, topic: str, payload: dict[str, Any]) -> None:
        publish(session, topic, payload)


@dataclass(frozen=True)
class Event:
    """What a handler receives."""

    id: int
    topic: str
    payload: dict[str, Any]
    attempt: int


Handler = Callable[[Session, Event], None]


class HandlerRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def register(self, topic: str, handler: Handler) -> None:
        self._handlers[topic].append(handler)

    def handlers_for(self, topic: str) -> list[Handler]:
        return list(self._handlers.get(topic, ()))


def backoff(attempt: int, base_seconds: float = 2.0, max_seconds: float = 300.0) -> timedelta:
    """Delay before retry number `attempt` (1-based): 2 s, 4 s, 8 s, ... capped at 5 minutes."""
    return timedelta(seconds=min(base_seconds * 2 ** (attempt - 1), max_seconds))


class OutboxDispatcher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        registry: HandlerRegistry,
        *,
        max_attempts: int = 10,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._max_attempts = max_attempts

    def process_one(self) -> bool:
        """Claim and process the oldest due event. Returns False when none is due."""
        with self._session_factory() as session, session.begin():
            row = session.execute(
                select(OutboxEvent)
                .where(OutboxEvent.status == "PENDING", OutboxEvent.available_at <= clock.now())
                .order_by(OutboxEvent.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if row is None:
                return False

            row.attempts += 1
            event = Event(id=row.id, topic=row.topic, payload=row.payload, attempt=row.attempts)
            context: dict[str, Any] = {"event_id": row.id, "topic": row.topic}
            if row.request_id is not None:
                context["request_id"] = row.request_id
            with structlog.contextvars.bound_contextvars(**context):
                self._handle(session, row, event)
            return True

    def _handle(self, session: Session, row: OutboxEvent, event: Event) -> None:
        """Run the topic's handlers and record the outcome on the claimed row."""
        started = time.perf_counter()
        try:
            # A savepoint: a failing handler's writes are undone, but the claim (row lock)
            # and the failure bookkeeping below stay in this transaction.
            with session.begin_nested():
                for handler in self._registry.handlers_for(event.topic):
                    handler(session, event)
        except Exception as exc:
            row.last_error = f"{type(exc).__name__}: {exc}"[:1000]
            if row.attempts >= self._max_attempts:
                row.status = "FAILED"
                log.error("outbox.failed", attempts=row.attempts)
            else:
                row.available_at = clock.now() + backoff(row.attempts)
                log.warning(
                    "outbox.retry_scheduled", attempts=row.attempts, error=type(exc).__name__
                )
            result = "failed" if row.status == "FAILED" else "retry"
            OUTBOX_EVENTS.labels(row.topic, result).observe(time.perf_counter() - started)
            return
        row.status = "DONE"
        row.processed_at = clock.now()
        elapsed = time.perf_counter() - started
        OUTBOX_EVENTS.labels(row.topic, "done").observe(elapsed)
        log.info("outbox.processed", duration_ms=round(elapsed * 1000, 2))

    def run_batch(
        self, max_events: int = 100, should_stop: Callable[[], bool] = lambda: False
    ) -> int:
        """Process due events until none is left, `max_events` is reached, or `should_stop()`.
        Stopping is checked between events, so an in-flight event always finishes."""
        processed = 0
        while processed < max_events and not should_stop():
            if not self.process_one():
                break
            processed += 1
        return processed


def measure_lag(session: Session) -> float:
    """Set the lag gauges from the due events (the pending index serves this); returns the
    lag in seconds."""
    now = clock.now()
    due, oldest = session.execute(
        select(func.count(), func.min(OutboxEvent.available_at)).where(
            OutboxEvent.status == "PENDING", OutboxEvent.available_at <= now
        )
    ).one()
    lag = max(0.0, (now - oldest).total_seconds()) if oldest is not None else 0.0
    OUTBOX_DUE.set(due)
    OUTBOX_LAG.set(lag)
    return lag
