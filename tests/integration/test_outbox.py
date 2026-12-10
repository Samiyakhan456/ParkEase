"""Transactional outbox and its dispatcher (spec 6.4, 16.2)."""

import threading
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import audit, clock, outbox
from app.core.audit import AuditLog
from app.core.outbox import Event, HandlerRegistry, OutboxDispatcher, OutboxEvent, backoff


def _publish(session_factory: sessionmaker[Session], topic: str = "test.ping", n: int = 1) -> None:
    with session_factory() as session:
        for i in range(n):
            outbox.publish(session, topic, {"i": i})
        session.commit()


def _events(session_factory: sessionmaker[Session]) -> list[OutboxEvent]:
    with session_factory() as session:
        return list(session.execute(select(OutboxEvent).order_by(OutboxEvent.id)).scalars())


def test_event_exists_only_if_the_producing_transaction_commits(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        outbox.publish(session, "test.rolled_back", {})
        session.rollback()
    _publish(session_factory, "test.committed")
    assert [e.topic for e in _events(session_factory)] == ["test.committed"]


def test_event_bus_interface_writes_to_the_outbox(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        outbox.OutboxEventBus().publish(session, "test.bus", {"a": 1})
        session.commit()
    assert [(e.topic, e.payload, e.status) for e in _events(session_factory)] == [
        ("test.bus", {"a": 1}, "PENDING")
    ]


def test_dispatcher_runs_handlers_and_marks_events_done(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    _publish(session_factory, n=2)
    seen: list[Event] = []
    registry = HandlerRegistry()
    registry.register("test.ping", lambda _s, event: seen.append(event))
    registry.register("test.ping", lambda _s, event: seen.append(event))  # several handlers

    processed = OutboxDispatcher(session_factory, registry).run_batch()

    assert processed == 2
    assert [(e.payload["i"], e.attempt) for e in seen] == [(0, 1), (0, 1), (1, 1), (1, 1)]
    for event in _events(session_factory):
        assert (event.status, event.attempts, event.processed_at) == ("DONE", 1, frozen_clock)


def test_events_without_handlers_are_marked_done(session_factory: sessionmaker[Session]) -> None:
    _publish(session_factory, "nobody.listens")
    assert OutboxDispatcher(session_factory, HandlerRegistry()).process_one() is True
    assert _events(session_factory)[0].status == "DONE"
    assert OutboxDispatcher(session_factory, HandlerRegistry()).process_one() is False


def test_handler_writes_commit_with_the_done_mark(session_factory: sessionmaker[Session]) -> None:
    def handler(session: Session, event: Event) -> None:
        audit.record(
            session,
            action="handled",
            entity_type="event",
            entity_id=event.id,
            actor_id=None,
            actor_role=None,
            meta=audit.SYSTEM,
        )

    _publish(session_factory)
    registry = HandlerRegistry()
    registry.register("test.ping", handler)
    OutboxDispatcher(session_factory, registry).run_batch()
    with session_factory() as session:
        assert session.execute(select(AuditLog.action)).scalar_one() == "handled"


def test_failing_handler_is_retried_with_backoff_and_its_writes_are_undone(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    calls = 0

    def flaky(session: Session, event: Event) -> None:
        nonlocal calls
        calls += 1
        audit.record(
            session,
            action="partial",
            entity_type="event",
            entity_id=event.id,
            actor_id=None,
            actor_role=None,
            meta=audit.SYSTEM,
        )
        if calls == 1:
            raise RuntimeError("provider timed out")

    _publish(session_factory)
    registry = HandlerRegistry()
    registry.register("test.ping", flaky)
    dispatcher = OutboxDispatcher(session_factory, registry)

    assert dispatcher.run_batch() == 1
    [event] = _events(session_factory)
    assert (event.status, event.attempts) == ("PENDING", 1)
    assert event.available_at == frozen_clock + timedelta(seconds=2)
    assert event.last_error == "RuntimeError: provider timed out"
    with session_factory() as session:
        assert session.query(AuditLog).count() == 0  # the failed attempt's write rolled back

    assert dispatcher.run_batch() == 0  # not due yet
    clock.advance(timedelta(seconds=2))
    assert dispatcher.run_batch() == 1
    [event] = _events(session_factory)
    assert (event.status, event.attempts) == ("DONE", 2)
    with session_factory() as session:
        assert session.query(AuditLog).count() == 1


def test_event_fails_permanently_after_max_attempts(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    def broken(_session: Session, _event: Event) -> None:
        raise ValueError("bad payload")

    _publish(session_factory)
    registry = HandlerRegistry()
    registry.register("test.ping", broken)
    dispatcher = OutboxDispatcher(session_factory, registry, max_attempts=3)
    for _ in range(3):
        dispatcher.run_batch()
        clock.advance(timedelta(minutes=10))
    [event] = _events(session_factory)
    assert (event.status, event.attempts) == ("FAILED", 3)
    assert dispatcher.run_batch() == 0


def test_backoff_doubles_and_is_capped() -> None:
    assert [backoff(n).total_seconds() for n in (1, 2, 3, 4)] == [2, 4, 8, 16]
    assert backoff(30).total_seconds() == 300


def test_scheduled_events_wait_until_available(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    with session_factory() as session:
        outbox.publish(session, "test.later", {}, available_at=frozen_clock + timedelta(minutes=30))
        session.commit()
    dispatcher = OutboxDispatcher(session_factory, HandlerRegistry())
    assert dispatcher.run_batch() == 0
    clock.advance(timedelta(minutes=30))
    assert dispatcher.run_batch() == 1


def test_run_batch_stops_between_events_when_asked(session_factory: sessionmaker[Session]) -> None:
    _publish(session_factory, n=5)
    processed: list[int] = []
    registry = HandlerRegistry()
    registry.register("test.ping", lambda _s, event: processed.append(event.id))
    dispatcher = OutboxDispatcher(session_factory, registry)
    assert dispatcher.run_batch(should_stop=lambda: len(processed) >= 2) == 2
    assert dispatcher.run_batch(max_events=2) == 2
    assert [e.status for e in _events(session_factory)] == ["DONE"] * 4 + ["PENDING"]


@pytest.mark.parametrize("workers", [4])
def test_parallel_workers_process_each_event_exactly_once(
    session_factory: sessionmaker[Session], workers: int
) -> None:
    """SKIP LOCKED: workers running side by side never take the same event (spec 16.2)."""
    _publish(session_factory, n=60)
    lock = threading.Lock()
    handled: list[int] = []

    def handler(_session: Session, event: Event) -> None:
        with lock:
            handled.append(event.id)

    registry = HandlerRegistry()
    registry.register("test.ping", handler)
    barrier = threading.Barrier(workers)

    def work() -> None:
        barrier.wait()
        OutboxDispatcher(session_factory, registry).run_batch(max_events=1000)

    threads = [threading.Thread(target=work) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(handled) == [e.id for e in _events(session_factory)]
    assert len(handled) == len(set(handled)) == 60
