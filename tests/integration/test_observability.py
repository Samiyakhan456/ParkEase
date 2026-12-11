"""Observability of spec 16.4 added at Gate 8b: booking and overstay counters, Redis latency and
availability, database statement timing, outbox lag and event timing, worker job durations,
the worker's own /metrics, and one request id from the API through the worker."""

import json
import socket
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta

import pytest
import structlog
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock, outbox
from app.core.config import Settings
from app.core.db import _kind
from app.core.jobs import PeriodicJob
from app.core.outbox import Event, HandlerRegistry, OutboxDispatcher, OutboxEvent, measure_lag
from app.core.redis import make_redis
from app.modules.booking import service as booking_service
from app.modules.booking.models import Booking
from app.worker import _sample, _serve_metrics
from tests.conftest import TEST_REDIS_URL, UNREACHABLE_REDIS_URL, make_settings
from tests.factories import (
    bearer,
    book,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    qr_token,
    scan,
    scanner_key,
    window,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def bookings(event: str) -> float:
    return sample("parkease_bookings_total", event=event)


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, title="Bandra")


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


# ---------- business counters ----------


def test_booking_counters_count_committed_changes_only(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    created, cancelled = bookings("created"), bookings("cancelled")
    start, end = window(frozen_clock)
    assert book(client, driver, spot, start, end, key="count-key-1").status_code == 201
    assert book(client, driver, spot, start, end, key="count-key-1").status_code == 201  # replay
    taken = book(client, bearer(settings, create_user(session_factory)), spot, start, end)
    assert taken.status_code == 409  # NO_AVAILABILITY: nothing was created
    assert bookings("created") - created == 1

    later = window(frozen_clock, starts_in=timedelta(days=3))
    confirmed = insert_booking(session_factory, spot, driver_id, *later)
    with session_factory() as session:  # a change that rolls back is not counted
        row = session.get(Booking, confirmed, with_for_update=True)
        assert row is not None
        booking_service.transition(session, row, "CANCELLED", actor="system", reason="test")
        session.rollback()
    assert bookings("cancelled") == cancelled
    response = client.post(f"{API}/bookings/{confirmed}/cancel", headers=driver, json={})
    assert response.status_code == 200, response.text
    assert bookings("cancelled") - cancelled == 1


def test_an_overstay_is_counted_when_the_late_exit_is_committed(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    key = scanner_key(session_factory, spot)
    overstays = sample("parkease_overstays_total")
    for late_by, counted in ((timedelta(minutes=5), 0), (timedelta(minutes=40), 1)):
        start = clock.now() + timedelta(hours=1)
        booking_id = insert_booking(
            session_factory, spot, driver_id, start, start + timedelta(hours=1)
        )
        token = qr_token(client, driver, booking_id)
        clock.freeze(start)
        assert scan(client, key, token, "ENTRY")["access_granted"]
        clock.freeze(start + timedelta(hours=1) + late_by)  # grace is 10 minutes
        assert scan(client, key, token, "EXIT")["access_granted"]
        assert sample("parkease_overstays_total") - overstays == counted


# ---------- Redis latency and availability ----------


def test_redis_commands_are_timed_and_availability_is_reported() -> None:
    working, broken = make_redis(TEST_REDIS_URL), make_redis(UNREACHABLE_REDIS_URL)
    assert working is not None and broken is not None
    pings = sample("parkease_redis_command_duration_seconds_count", command="PING")
    pipelines = sample("parkease_redis_command_duration_seconds_count", command="PIPELINE")
    working.ping()
    pipe = working.pipeline(transaction=False)
    pipe.get("x")
    pipe.execute()
    assert sample("parkease_redis_command_duration_seconds_count", command="PING") - pings == 1
    assert (
        sample("parkease_redis_command_duration_seconds_count", command="PIPELINE") - pipelines == 1
    )
    assert sample("parkease_redis_up") == 1

    errors = sample("parkease_redis_errors_total", command="PING")
    with pytest.raises(Exception):  # noqa: B017 - redis raises ConnectionError
        broken.ping()
    assert sample("parkease_redis_errors_total", command="PING") - errors == 1
    assert sample("parkease_redis_up") == 0
    working.ping()
    assert sample("parkease_redis_up") == 1


def test_each_scrape_and_each_worker_sample_checks_redis(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    broken = make_redis(UNREACHABLE_REDIS_URL)
    _sample(session_factory, broken)  # the worker's sampling step, with Redis down
    assert sample("parkease_redis_up") == 0
    pings = sample("parkease_redis_command_duration_seconds_count", command="PING")
    assert "parkease_redis_up 1.0" in client.get("/metrics").text
    assert sample("parkease_redis_command_duration_seconds_count", command="PING") - pings == 1
    _sample(session_factory, broken)
    assert sample("parkease_redis_up") == 0
    _sample(session_factory, make_redis(TEST_REDIS_URL))
    assert sample("parkease_redis_up") == 1


# ---------- database statement timing ----------


def test_database_statements_are_timed_by_kind(engine: Engine) -> None:
    selects = sample("parkease_db_query_duration_seconds_count", kind="SELECT")
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    assert sample("parkease_db_query_duration_seconds_count", kind="SELECT") - selects == 1
    assert [
        _kind(statement)
        for statement in (
            "  select 1",
            "INSERT INTO t VALUES (1)",
            "update t set a = 1",
            "DELETE FROM t",
            "WITH c AS (SELECT 1) UPDATE t SET a = 1",
            "WITH c AS (SELECT 1) SELECT * FROM c",
            "SAVEPOINT sa_savepoint_1",
            "",
        )
    ] == ["SELECT", "INSERT", "UPDATE", "DELETE", "UPDATE", "SELECT", "OTHER", "OTHER"]


# ---------- outbox lag, event timing, request ids ----------


def publish(session_factory: sessionmaker[Session], topic: str, available_at: datetime) -> None:
    with session_factory() as session:
        outbox.publish(session, topic, {}, available_at=available_at)
        session.commit()


def test_outbox_lag_is_the_wait_of_the_oldest_due_event(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    with session_factory() as session:
        assert measure_lag(session) == 0
    publish(session_factory, "test.lag", frozen_clock - timedelta(seconds=30))
    publish(session_factory, "test.lag", frozen_clock - timedelta(seconds=5))
    publish(session_factory, "test.lag", frozen_clock + timedelta(minutes=1))  # not due yet
    with session_factory() as session:
        assert measure_lag(session) == 30
    assert sample("parkease_outbox_lag_seconds") == 30
    assert sample("parkease_outbox_due_events") == 2

    done = sample("parkease_outbox_event_duration_seconds_count", topic="test.lag", result="done")
    assert OutboxDispatcher(session_factory, HandlerRegistry()).run_batch() == 2
    after = sample("parkease_outbox_event_duration_seconds_count", topic="test.lag", result="done")
    assert after - done == 2
    with session_factory() as session:
        assert measure_lag(session) == 0
    assert sample("parkease_outbox_due_events") == 0


def test_worker_logs_carry_the_request_id_that_caused_them(
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def first(session: Session, event: Event) -> None:
        structlog.get_logger("test").info("test.handled_first")
        outbox.publish(session, "test.second", {})

    def second(session: Session, event: Event) -> None:
        structlog.get_logger("test").info("test.handled_second")

    registry = HandlerRegistry()
    registry.register("test.first", first)
    registry.register("test.second", second)
    with structlog.contextvars.bound_contextvars(request_id="req-from-the-api"):
        publish(session_factory, "test.first", frozen_clock)
    capsys.readouterr()
    assert OutboxDispatcher(session_factory, registry).run_batch() == 2
    lines = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    handled = {line["event"]: line for line in lines if line["event"].startswith("test.")}
    assert handled["test.handled_first"]["request_id"] == "req-from-the-api"
    assert handled["test.handled_second"]["request_id"] == "req-from-the-api"
    assert {line["request_id"] for line in lines if line["event"] == "outbox.processed"} == {
        "req-from-the-api"
    }
    with session_factory() as session:
        ids = session.scalars(select(OutboxEvent.request_id)).all()
    assert ids == ["req-from-the-api", "req-from-the-api"]


def test_an_api_request_id_reaches_the_events_it_publishes(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    response = client.post(
        f"{API}/bookings",
        headers={**driver, "Idempotency-Key": uuid.uuid4().hex, "X-Request-ID": "trace-me-123"},
        json={
            "listing_id": str(spot),
            "booking_type": "HOURLY",
            "start_time": window(frozen_clock)[0].isoformat(),
            "end_time": window(frozen_clock)[1].isoformat(),
            "vehicle_type": "CAR",
        },
    )
    assert response.status_code == 201, response.text
    with session_factory() as session:
        published = session.execute(select(OutboxEvent.topic, OutboxEvent.request_id)).all()
    assert published and {request_id for _, request_id in published} == {"trace-me-123"}


def test_periodic_jobs_are_timed_and_each_run_has_its_own_request_id(
    session_factory: sessionmaker[Session], frozen_clock: datetime
) -> None:
    def work(session: Session) -> int:
        outbox.publish(session, "test.from_job", {})
        return 1

    def broken(session: Session) -> int:
        raise RuntimeError("boom")

    ok = sample("parkease_job_duration_seconds_count", job="test.job", result="ok")
    failed = sample("parkease_job_duration_seconds_count", job="test.broken", result="failed")
    job = PeriodicJob("test.job", 0, work)
    assert job.run_if_due(session_factory) == 1
    assert job.run_if_due(session_factory) == 1
    assert PeriodicJob("test.broken", 0, broken).run_if_due(session_factory) == 0
    assert sample("parkease_job_duration_seconds_count", job="test.job", result="ok") - ok == 2
    after = sample("parkease_job_duration_seconds_count", job="test.broken", result="failed")
    assert after - failed == 1
    with session_factory() as session:
        ids = session.scalars(select(OutboxEvent.request_id)).all()
    assert len(ids) == 2 and len(set(ids)) == 2 and all(ids)


# ---------- the worker's /metrics ----------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def fetch(url: str, token: str | None = None) -> tuple[int, str]:
    request = urllib.request.Request(url)  # noqa: S310 - a local http URL built here
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, ""


def test_the_worker_serves_its_own_metrics_under_the_api_token_rule(
    caplog: pytest.LogCaptureFixture,
) -> None:
    port = free_port()
    secret = uuid.uuid4().hex
    server = _serve_metrics(make_settings(worker_metrics_port=port, metrics_token=secret))
    assert server is not None
    try:
        base = f"http://127.0.0.1:{port}"
        assert fetch(f"{base}/metrics")[0] == 401
        assert fetch(f"{base}/metrics", "wrong")[0] == 401
        status, body = fetch(f"{base}/metrics", secret)
        assert status == 200
        assert "parkease_outbox_lag_seconds" in body and "parkease_job_duration_seconds" in body
        assert fetch(f"{base}/other", secret)[0] == 404
        # A taken port: logged, and the worker carries on without metrics.
        assert _serve_metrics(make_settings(worker_metrics_port=port)) is None
        assert "worker.metrics_unavailable" in caplog.text
    finally:
        server.shutdown()
        server.server_close()


def test_the_worker_does_not_serve_metrics_in_production_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _serve_metrics(make_settings(worker_metrics_port=0)) is None  # turned off
    settings = make_settings(worker_metrics_port=free_port(), metrics_token="")
    monkeypatch.setattr(type(settings), "is_production", property(lambda self: True))
    assert _serve_metrics(settings) is None
