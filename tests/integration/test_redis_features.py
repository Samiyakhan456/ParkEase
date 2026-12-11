"""The Redis keys of spec 13 added at Gate 8b (DECISIONS D76): operation locks, the
`qr:{credentialId}` fast reject, the `idempotency:{key}` fast path and hot zones.

Redis is never the source of truth: every test here also shows that the answer is the one the
database gives. `test_redis_degradation.py` covers Redis being stopped or wiped mid-flow."""

import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from redis import Redis
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock, idempotency
from app.core.after_commit import after_commit
from app.core.config import Settings
from app.core.idempotency import IdempotencyCache, IdempotencyRecord, StoredResponse
from app.core.locks import Locks
from app.core.redis import RedisGuard
from app.main import create_app
from app.modules.access import service as access_service
from app.modules.access.models import EntryLog, QrCredential
from app.modules.booking import service as booking_service
from app.modules.booking.models import Booking
from app.modules.geo import geohash
from tests.conftest import UNREACHABLE_REDIS_URL, make_settings
from tests.factories import (
    bearer,
    book,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    offset,
    qr_token,
    scan,
    scanner_key,
    window,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def lookups(cache: str, result: str) -> float:
    return sample("parkease_cache_lookups_total", cache=cache, result=result)


def locks_counted(lock: str, result: str) -> float:
    return sample("parkease_locks_total", lock=lock, result=result)


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, title="Bandra")


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def key(session_factory: sessionmaker[Session], spot: uuid.UUID) -> str:
    return scanner_key(session_factory, spot)


@pytest.fixture
def times(frozen_clock: datetime) -> tuple[datetime, datetime]:
    start = frozen_clock + timedelta(hours=1)
    return start, start + timedelta(hours=2)


def entry_logs(session_factory: sessionmaker[Session]) -> list[tuple[str, bool, str | None]]:
    with session_factory() as session:
        rows = session.scalars(select(EntryLog).order_by(EntryLog.id))
        return [(row.action, row.success, row.reason_if_failed) for row in rows]


def credential_id(session_factory: sessionmaker[Session], booking_id: uuid.UUID) -> uuid.UUID:
    with session_factory() as session:
        return session.execute(
            select(QrCredential.id).where(QrCredential.booking_id == booking_id)
        ).scalar_one()


def without_request_id(answer: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in answer.items() if k not in ("request_id", "scanned_at")}


# ---------- operation locks (booking_lock, entry_lock) ----------


def test_a_lock_is_held_once_and_only_its_holder_releases_it(redis_client: Redis) -> None:
    locks = Locks(RedisGuard(redis_client, name="test"))
    with locks.hold("t_lock:1", lease_seconds=5, wait_seconds=0) as first:
        assert first
        assert 0 < redis_client.pttl("t_lock:1") <= 5000
        with locks.hold("t_lock:1", lease_seconds=5, wait_seconds=0.05) as second:
            assert not second  # busy: the caller goes ahead without it
    assert not redis_client.exists("t_lock:1")

    # A holder whose lease ran out never deletes the lock someone else took since.
    stale = locks.hold("t_lock:2", lease_seconds=0.05, wait_seconds=0)
    assert stale.__enter__()
    time.sleep(0.1)
    fresh = locks.hold("t_lock:2", lease_seconds=5, wait_seconds=0)
    assert fresh.__enter__()
    stale.__exit__(None, None, None)
    assert redis_client.exists("t_lock:2")
    fresh.__exit__(None, None, None)
    assert not redis_client.exists("t_lock:2")


def test_locks_go_ahead_without_redis_and_stop_trying_for_a_while(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = locks_counted("t_lock", "bypass")
    for client in (None, Redis.from_url(UNREACHABLE_REDIS_URL)):
        locks = Locks(RedisGuard(client, name="test"))
        for _ in range(3):
            with locks.hold("t_lock:x", lease_seconds=1, wait_seconds=1) as held:
                assert not held
    assert locks_counted("t_lock", "bypass") - before == 6
    assert caplog.text.count("redis.unavailable") == 1  # one failure, then the guard waits


def test_a_booking_waits_for_the_spot_lock_then_books_anyway(
    client: TestClient,
    redis_client: Redis,
    spot: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acquired = locks_counted("booking_lock", "acquired")
    assert book(client, driver, spot, *window(frozen_clock)).status_code == 201
    assert locks_counted("booking_lock", "acquired") - acquired == 1
    assert not redis_client.exists(f"booking_lock:{spot}")  # released after the commit

    # Held by a request that died: the next one waits, then the database decides.
    monkeypatch.setattr(booking_service, "BOOKING_LOCK_WAIT_SECONDS", 0.2)
    redis_client.set(f"booking_lock:{spot}", "someone-else", px=60_000)
    busy = locks_counted("booking_lock", "busy")
    later = window(frozen_clock, starts_in=timedelta(days=2))
    assert book(client, driver, spot, *later).status_code == 201
    assert locks_counted("booking_lock", "busy") - busy == 1
    assert redis_client.get(f"booking_lock:{spot}") == b"someone-else"  # not ours to delete


def test_a_scan_of_a_live_pass_takes_the_entry_lock(
    client: TestClient,
    redis_client: Redis,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    acquired = locks_counted("entry_lock", "acquired")
    assert scan(client, key, token, "ENTRY")["access_granted"]
    assert locks_counted("entry_lock", "acquired") - acquired == 1
    assert not redis_client.exists(f"entry_lock:{booking_id}")


# ---------- after-commit hook ----------


def test_redis_writes_wait_for_the_commit_and_are_dropped_on_rollback(
    session_factory: sessionmaker[Session],
) -> None:
    ran: list[str] = []
    with session_factory() as session:
        session.execute(text("SELECT 1"))
        after_commit(session, lambda: ran.append("rolled back"))
        session.rollback()
        session.execute(text("SELECT 1"))
        after_commit(session, lambda: ran.append("kept"))
        with pytest.raises(RuntimeError), session.begin_nested():  # a savepoint changes nothing
            raise RuntimeError
        after_commit(session, lambda: 1 / 0)  # a failing callback does not stop the others
        after_commit(session, lambda: ran.append("also kept"))
        assert ran == []
        session.commit()
    assert ran == ["kept", "also kept"]


# ---------- idempotency:{key} ----------


def test_a_stored_answer_is_copied_to_redis_after_the_commit_and_read_from_it(
    session_factory: sessionmaker[Session], redis_client: Redis, frozen_clock: datetime
) -> None:
    cache = IdempotencyCache(RedisGuard(redis_client, name="test"))
    with session_factory() as session:
        assert idempotency.begin(session, "t", "key-0001", "h1", cache=cache) is None
        idempotency.finish(session, "t", "key-0001", 201, {"id": 1}, cache=cache)
        assert list(redis_client.scan_iter("idempotency:*")) == []  # not before the commit
        session.commit()
    (copy,) = list(redis_client.scan_iter("idempotency:*"))
    assert 0 < redis_client.ttl(copy) <= 24 * 3600

    # Answered from Redis: even with the row gone it is the stored answer.
    with session_factory() as session:
        session.execute(delete(IdempotencyRecord))
        session.commit()
    hits = lookups("idempotency", "hit")
    with session_factory() as session:
        stored = idempotency.begin(session, "t", "key-0001", "h1", cache=cache)
        assert stored == StoredResponse(201, {"id": 1})
        with pytest.raises(idempotency.AppError) as reused:
            idempotency.begin(session, "t", "key-0001", "h2", cache=cache)
        assert reused.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert lookups("idempotency", "hit") - hits == 1

    # Past the key's expiry the copy is ignored, as the table would ignore the row.
    clock.freeze(frozen_clock + timedelta(hours=25))
    with session_factory() as session:
        assert idempotency.begin(session, "t", "key-0001", "h1", cache=cache) is None


def test_redis_gets_no_copy_of_a_rolled_back_or_provisional_answer(
    session_factory: sessionmaker[Session], redis_client: Redis, frozen_clock: datetime
) -> None:
    cache = IdempotencyCache(RedisGuard(redis_client, name="test"))
    with session_factory() as session:
        idempotency.begin(session, "t", "key-0002", "h", cache=cache)
        idempotency.finish(session, "t", "key-0002", 201, {"n": 1}, cache=cache)
        session.rollback()
        idempotency.begin(session, "t", "key-0003", "h", cache=cache)
        idempotency.finish(session, "t", "key-0003", 200, {"provisional": True})  # no cache
        session.commit()
    assert list(redis_client.scan_iter("idempotency:*")) == []


def test_a_booking_retry_is_answered_from_redis_with_the_first_answer(
    client: TestClient,
    redis_client: Redis,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    start, end = window(frozen_clock)
    first = book(client, driver, spot, start, end, key="retry-key-1")
    assert first.status_code == 201
    hits = lookups("idempotency", "hit")
    again = book(client, driver, spot, start, end, key="retry-key-1")
    assert again.status_code == 201
    assert again.json() == first.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert lookups("idempotency", "hit") - hits == 1
    other = book(client, driver, spot, start, end + timedelta(hours=1), key="retry-key-1")
    assert (other.status_code, other.json()["error"]["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")

    redis_client.flushdb()  # Redis lost everything: the table still answers
    after_wipe = book(client, driver, spot, start, end, key="retry-key-1")
    assert after_wipe.json() == first.json()
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Booking)) == 1


# ---------- qr:{credentialId} ----------


def test_a_revoked_pass_is_refused_from_redis_with_the_database_answer_QR_R9(
    client: TestClient,
    redis_client: Redis,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, driver, booking_id)
    revoked = client.post(
        f"{API}/bookings/{booking_id}/qr/revoke", headers=admin, json={"reason": "Fraud check"}
    )
    assert revoked.status_code == 200, revoked.text
    clock.freeze(times[0])
    qr_key = f"qr:{credential_id(session_factory, booking_id)}"

    from_db = scan(client, key, token)
    assert (from_db["access_granted"], from_db["reason"]) == (False, "QR_REVOKED")
    assert redis_client.exists(qr_key)
    with session_factory() as session:  # kept for the pass's validity window, no longer
        credential = session.get(QrCredential, credential_id(session_factory, booking_id))
        assert credential is not None
        valid_for = (credential.valid_until - times[0]).total_seconds()
    assert valid_for - 5 <= redis_client.ttl(qr_key) <= valid_for

    hits = lookups("qr", "hit")
    from_redis = scan(client, key, token)
    assert lookups("qr", "hit") - hits == 1
    assert without_request_id(from_redis) == without_request_id(from_db)
    redis_client.flushdb()
    assert without_request_id(scan(client, key, token)) == without_request_id(from_db)
    # Every attempt is still logged in PostgreSQL (ACCESS-R1).
    assert entry_logs(session_factory) == [("ENTRY", False, "QR_REVOKED")] * 3


def test_a_used_pass_is_refused_from_redis_with_the_database_answer_QR_R6(
    client: TestClient,
    redis_client: Redis,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"]
    assert not list(redis_client.scan_iter("qr:*"))  # a pass in use is never cached
    clock.freeze(end)
    assert scan(client, key, token, "EXIT")["access_granted"]

    answers = {}
    for source in ("database", "redis"):
        hits = lookups("qr", "hit")
        answers[source] = [
            without_request_id(scan(client, key, token, action)) for action in ("ENTRY", "EXIT")
        ]
        assert lookups("qr", "hit") - hits == (2 if source == "redis" else 1)
    assert answers["redis"] == answers["database"]
    assert [(a["reason"], a["message"]) for a in answers["redis"]] == [
        ("BOOKING_NOT_CONFIRMED", access_service.ALREADY_LEFT),
        ("NOT_CHECKED_IN", access_service.ALREADY_LEFT),
    ]
    assert (
        entry_logs(session_factory)[2:]
        == [
            ("ENTRY", False, "BOOKING_NOT_CONFIRMED"),
            ("EXIT", False, "NOT_CHECKED_IN"),
        ]
        * 2
    )


def test_a_cached_pass_still_reads_as_not_found_at_another_parking_ACCESS_R3(
    client: TestClient,
    redis_client: Redis,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, driver, booking_id)
    client.post(f"{API}/bookings/{booking_id}/qr/revoke", headers=admin, json={"reason": "x" * 8})
    clock.freeze(times[0])
    assert scan(client, key, token)["reason"] == "QR_REVOKED"  # now in Redis
    elsewhere = insert_listing(
        session_factory, insert_host(session_factory), *offset(LAT, LNG, 900, 0)
    )
    hits = lookups("qr", "hit")
    there = scan(client, scanner_key(session_factory, elsewhere), token)
    assert lookups("qr", "hit") - hits == 1
    assert (there["reason"], there["booking"]) == ("BOOKING_NOT_FOUND", None)


# ---------- hot zones ----------


def hot_zones(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get(f"{API}/admin/metrics/hotzones", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_searches_are_counted_per_area_and_listed_for_admins(
    client: TestClient,
    admin: dict[str, str],
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    here, there = (LAT, LNG), offset(LAT, LNG, 5000, 5000)
    for _ in range(3):
        assert client.get(f"{API}/search/nearby", params={"lat": LAT, "lng": LNG}).is_success
    later_page = {"lat": LAT, "lng": LNG, "offset": 20}  # the same search: not counted again
    assert client.get(f"{API}/search/nearby", params=later_page).is_success
    box = {
        "min_lat": there[0] - 0.001,
        "min_lng": there[1] - 0.001,
        "max_lat": there[0] + 0.001,
        "max_lng": there[1] + 0.001,
    }
    assert client.get(f"{API}/search/bbox", params=box).is_success

    zones = hot_zones(client, admin)
    assert (zones["window_seconds"], zones["available"]) == (3600, True)
    assert [(z["geohash"], z["searches"]) for z in zones["items"]] == [
        (geohash.encode(*here, 6), 3),
        (geohash.encode(*there, 6), 1),
    ]
    first = zones["items"][0]
    min_lng, min_lat, max_lng, max_lat = first["bbox"]
    assert min_lat <= LAT <= max_lat and min_lng <= LNG <= max_lng
    assert client.get(f"{API}/admin/metrics/hotzones", headers=driver).status_code == 403

    clock.freeze(frozen_clock + timedelta(minutes=50))  # still inside the hour
    assert len(hot_zones(client, admin)["items"]) == 2
    clock.freeze(frozen_clock + timedelta(hours=2))
    assert hot_zones(client, admin)["items"] == []


def test_hot_zones_are_empty_but_search_works_without_redis(
    settings: Settings,
    session_factory: sessionmaker[Session],
    tmp_path: Path,
    frozen_clock: datetime,
) -> None:
    app = create_app(
        make_settings(
            database_url=settings.database_url,
            redis_url=UNREACHABLE_REDIS_URL,
            storage_dir=tmp_path / "u",
            private_storage_dir=tmp_path / "p",
        )
    )
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    with TestClient(app) as client:
        assert client.get(f"{API}/search/nearby", params={"lat": LAT, "lng": LNG}).is_success
        assert hot_zones(client, admin) == {
            "window_seconds": 3600,
            "available": False,
            "items": [],
        }
