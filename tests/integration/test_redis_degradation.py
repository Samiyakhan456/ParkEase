"""Spec 18 item 10, spec 13: with Redis stopped, dying mid-flow or wiped, search, booking, scans
and rate limiting still behave. One flow runs in every case; its answers must be the ones the
database gives. The documented degradations (DECISIONS D76) are checked too: caches are
bypassed, `/readyz` says "degraded", rate limits fall back to each process's own buckets, hot
zones are empty and lost counts stay lost.

"Dying mid-flow" gives the app's live Redis client a connection pool for a closed port, which
is what the client sees when the server stops (the shared test Redis cannot be stopped)."""

import json
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import ConnectionPool, Redis
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.locks import Locks
from app.core.redis import RedisGuard
from app.main import create_app
from app.modules.access import service as access_service
from app.modules.booking.models import Booking
from tests.conftest import TEST_REDIS_URL, UNREACHABLE_REDIS_URL, make_settings
from tests.factories import (
    bearer,
    book,
    booking_body,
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


def app_with(settings: Settings, tmp_path: Path, redis_url: str, **overrides: Any) -> FastAPI:
    return create_app(
        make_settings(
            database_url=settings.database_url,
            redis_url=redis_url,
            storage_dir=tmp_path / "uploads",
            private_storage_dir=tmp_path / "private",
            **overrides,
        )
    )


def swap_pool(client: Redis, url: str) -> ConnectionPool:
    """Point a live client somewhere else (every user of the client follows); returns the old
    pool."""
    old = client.connection_pool
    client.connection_pool = ConnectionPool.from_url(
        url, socket_timeout=0.5, socket_connect_timeout=0.5
    )
    old.disconnect()
    return old


def kill_redis(app: FastAPI) -> None:
    """What the app sees when Redis stops: every connection refused from now on."""
    swap_pool(app.state.redis, UNREACHABLE_REDIS_URL)


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, title="Bandra")


# ---------- the flow ----------


def titles(client: TestClient, path: str, params: dict[str, Any]) -> list[str]:
    response = client.get(f"{API}/search/{path}", params=params)
    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()["items"]]


def run_flow(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
    between: Callable[[str], None],
) -> dict[str, Any]:
    """Search, book (with retries and a competing request), scan in and out, refuse replays
    and a revoked pass. `between(step)` runs before each step (to wipe or stop Redis)."""
    driver_id = create_user(session_factory)
    driver = bearer(settings, driver_id)
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    key = scanner_key(session_factory, spot)
    seen: dict[str, Any] = {}

    between("search")
    near = {"lat": LAT, "lng": LNG}
    box = {
        "min_lat": LAT - 0.01,
        "min_lng": LNG - 0.01,
        "max_lat": LAT + 0.01,
        "max_lng": LNG + 0.01,
    }
    assert titles(client, "nearby", near) == titles(client, "nearby", near) == ["Bandra"]
    assert titles(client, "bbox", box) == ["Bandra"]

    between("book")
    start, end = window(frozen_clock)
    first = book(client, driver, spot, start, end, key="degraded-key-1")
    assert first.status_code == 201, first.text
    between("retry")
    again = book(client, driver, spot, start, end, key="degraded-key-1")
    assert (again.status_code, again.json()) == (201, first.json())
    reused = book(client, driver, spot, start, end + timedelta(hours=1), key="degraded-key-1")
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    between("compete")
    other = bearer(settings, create_user(session_factory))
    taken = book(client, other, spot, start, end)
    assert (taken.status_code, taken.json()["error"]["code"]) == (409, "NO_AVAILABILITY")
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Booking)) == 1

    between("scan")
    visit_start = frozen_clock + timedelta(hours=1)
    visit = (visit_start, visit_start + timedelta(hours=2))
    booking_id = insert_booking(session_factory, spot, driver_id, *visit, slot_index=1)
    token = qr_token(client, driver, booking_id)
    clock.freeze(visit[0])
    answers = [scan(client, key, token, "ENTRY"), scan(client, key, token, "ENTRY")]
    between("exit")
    clock.freeze(visit[1])
    answers += [scan(client, key, token, "EXIT"), scan(client, key, token, "ENTRY")]
    between("replay")
    answers.append(scan(client, key, token, "ENTRY"))
    seen["scans"] = [(a["access_granted"], a["reason"], a["message"]) for a in answers]
    clock.freeze(frozen_clock)

    between("revoke")
    revoked_id = insert_booking(
        session_factory, spot, driver_id, *window(frozen_clock, starts_in=timedelta(days=5))
    )
    revoked_token = qr_token(client, driver, revoked_id)
    revoke = client.post(
        f"{API}/bookings/{revoked_id}/qr/revoke", headers=admin, json={"reason": "Fraud check"}
    )
    assert revoke.status_code == 200, revoke.text
    seen["revoked"] = [scan(client, key, revoked_token)["reason"] for _ in range(2)]

    between("ready")
    seen["ready"] = client.get("/readyz").json()["checks"]["redis"]
    seen["hot_zones"] = client.get(f"{API}/admin/metrics/hotzones", headers=admin).json()
    return seen


EXPECTED_SCANS = [
    (True, None, access_service.MESSAGES["ENTRY"]),
    (False, "ALREADY_CHECKED_IN", access_service.MESSAGES["ALREADY_CHECKED_IN"]),
    (True, None, access_service.MESSAGES["EXIT"]),
    (False, "BOOKING_NOT_CONFIRMED", access_service.ALREADY_LEFT),
    (False, "BOOKING_NOT_CONFIRMED", access_service.ALREADY_LEFT),
]


def check(seen: dict[str, Any], *, redis: str, zones_available: bool) -> None:
    assert seen["scans"] == EXPECTED_SCANS
    assert seen["revoked"] == ["QR_REVOKED", "QR_REVOKED"]
    assert seen["ready"] == redis
    assert seen["hot_zones"]["available"] is zones_available


def nothing(_step: str) -> None:
    pass


def test_the_flow_with_redis_working(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    """The reference: the same flow with Redis up gives these answers."""
    seen = run_flow(client, settings, session_factory, spot, frozen_clock, nothing)
    check(seen, redis="ok", zones_available=True)
    assert seen["hot_zones"]["items"][0]["searches"] == 3  # nearby twice, bbox once


@pytest.mark.parametrize(
    ("redis_url", "status"), [("", "disabled"), (UNREACHABLE_REDIS_URL, "degraded")]
)
def test_the_flow_with_redis_stopped(
    redis_url: str,
    status: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    frozen_clock: datetime,
    tmp_path: Path,
) -> None:
    with TestClient(app_with(settings, tmp_path, redis_url)) as client:
        seen = run_flow(client, settings, session_factory, spot, frozen_clock, nothing)
    check(seen, redis=status, zones_available=False)
    assert seen["hot_zones"]["items"] == []


@pytest.mark.parametrize("dies_before", ["book", "retry", "scan", "exit", "replay"])
def test_the_flow_when_redis_dies_mid_flow(
    dies_before: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    redis_client: Redis,
    spot: uuid.UUID,
    frozen_clock: datetime,
    tmp_path: Path,
) -> None:
    app = app_with(settings, tmp_path, TEST_REDIS_URL)

    def between(step: str) -> None:
        if step == dies_before:
            kill_redis(app)

    with TestClient(app) as client:
        seen = run_flow(client, settings, session_factory, spot, frozen_clock, between)
    check(seen, redis="degraded", zones_available=False)


def test_the_flow_when_redis_loses_its_data_at_every_step(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    redis_client: Redis,
    spot: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    wiped: list[str] = []

    def between(step: str) -> None:
        redis_client.flushdb()
        wiped.append(step)

    seen = run_flow(client, settings, session_factory, spot, frozen_clock, between)
    assert len(wiped) == 9
    check(seen, redis="ok", zones_available=True)
    assert seen["hot_zones"]["items"] == []  # the searches were counted, then wiped


# ---------- concurrency without Redis locks ----------


@contextmanager
def serving(app: FastAPI) -> Iterator[str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        threading.Event().wait(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}{API}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def post(url: str, headers: dict[str, str], body: dict[str, Any]) -> int:
    request = urllib.request.Request(  # noqa: S310 (a local test server)
        url,
        data=json.dumps(body).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return int(response.status)
    except urllib.error.HTTPError as error:
        return int(error.code)


def test_parallel_bookings_without_redis_still_fill_each_slot_once_BOOK_R1(
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    tmp_path: Path,
) -> None:
    """No `booking_lock` at all: the exclusion constraint alone decides (spec 13)."""
    listing = insert_listing(session_factory, insert_host(session_factory), LAT, LNG, capacity=2)
    start, end = window(frozen_clock)
    body = booking_body(listing, start, end)
    people = [bearer(settings, create_user(session_factory)) for _ in range(30)]
    barrier = threading.Barrier(len(people))
    with serving(app_with(settings, tmp_path, UNREACHABLE_REDIS_URL)) as base:

        def attempt(headers: dict[str, str]) -> int:
            barrier.wait()
            return post(f"{base}/bookings", {**headers, "Idempotency-Key": uuid.uuid4().hex}, body)

        with ThreadPoolExecutor(max_workers=len(people)) as pool:
            statuses = list(pool.map(attempt, people))
    assert sorted(statuses) == [201, 201] + [409] * 28
    with session_factory() as session:
        slots = session.scalars(select(Booking.slot_index).where(Booking.spot_id == listing)).all()
    assert sorted(slots) == [1, 2]


# ---------- rate limiting ----------


def test_rate_limits_hold_without_redis_and_restart_after_a_wipe(
    settings: Settings,
    redis_client: Redis,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    near = {"lat": LAT, "lng": LNG}
    for redis_url in (UNREACHABLE_REDIS_URL, TEST_REDIS_URL):
        app = app_with(settings, tmp_path, redis_url, search_requests_per_minute=3)
        with TestClient(app) as client:
            codes = [client.get(f"{API}/search/nearby", params=near).status_code for _ in range(4)]
            assert codes == [200, 200, 200, 429]
            limited = client.get(f"{API}/search/nearby", params=near)
            assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
            if redis_url == TEST_REDIS_URL:  # documented: a wipe empties the buckets
                redis_client.flushdb()
                assert client.get(f"{API}/search/nearby", params=near).status_code == 200
    assert capsys.readouterr().out.count('"event": "rate_limit.redis_unavailable"') == 1


# ---------- recovery ----------


def test_redis_helpers_use_redis_again_once_it_is_back(redis_client: Redis) -> None:
    client = Redis.from_url(TEST_REDIS_URL, socket_timeout=0.5, socket_connect_timeout=0.5)
    locks = Locks(RedisGuard(client, name="test", retry_after=0.05))
    with locks.hold("t_lock:back", lease_seconds=1, wait_seconds=0) as held:
        assert held
    swap_pool(client, UNREACHABLE_REDIS_URL)  # Redis stops
    with locks.hold("t_lock:back", lease_seconds=1, wait_seconds=0) as held:
        assert not held
    swap_pool(client, TEST_REDIS_URL)  # Redis is back
    threading.Event().wait(0.1)  # and the guard's pause is over
    with locks.hold("t_lock:back", lease_seconds=1, wait_seconds=0) as held:
        assert held
