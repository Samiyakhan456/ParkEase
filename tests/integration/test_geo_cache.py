"""The nearby-search cache (spec 13, GEO-R1): keys by geohash cell and filters, candidate ids
re-checked against the database on every hit, invalidation by cell version, and search with
Redis off or failing."""

import random
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from redis import Redis
from sqlalchemy.orm import Session, sessionmaker

from app.core import outbox
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher
from app.main import create_app
from app.modules.geo import geohash
from app.modules.geo import service as geo_service
from app.modules.geo.cache import GeoCache
from app.modules.host.models import Host
from app.modules.listing.models import ParkingSpot
from app.worker import build_registry
from tests.conftest import UNREACHABLE_REDIS_URL, make_settings
from tests.factories import bearer, create_user, insert_host, insert_listing, live_listing, offset

API = "/api/v1"
CENTRE = (19.0760, 72.8777)


def lookups(result: str) -> float:
    value = REGISTRY.get_sample_value(
        "parkease_cache_lookups_total", {"cache": "nearby", "result": result}
    )
    return value or 0.0


def counts() -> dict[str, float]:
    return {result: lookups(result) for result in ("hit", "miss", "bypass", "skipped")}


def delta(before: dict[str, float]) -> dict[str, float]:
    return {
        result: lookups(result) - value
        for result, value in before.items()
        if lookups(result) != value
    }


def nearby(client: TestClient, **params: Any) -> dict[str, Any]:
    params.setdefault("lat", CENTRE[0])
    params.setdefault("lng", CENTRE[1])
    response = client.get(f"{API}/search/nearby", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def titles(body: dict[str, Any]) -> list[str]:
    return [item["title"] for item in body["items"]]


@pytest.fixture
def host(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


def run_worker(session_factory: sessionmaker[Session], redis_client: Redis) -> int:
    registry = build_registry(GeoCache(redis_client, nearby_ttl_seconds=60))
    return OutboxDispatcher(session_factory, registry).run_batch()


# ---------- keys and hits ----------


def test_geo_r1_repeat_searches_in_one_cell_hit_the_cache(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    redis_client: Redis,
) -> None:
    insert_listing(session_factory, host, *CENTRE, title="here", price_hourly_paise=3000)
    cell = geohash.encode(*CENTRE, 6)
    min_lat, _, _, max_lng = geohash.bounds(cell)
    neighbour = (min_lat + 0.0001, max_lng - 0.0001)  # another point in the same cell
    before = counts()
    first = nearby(client)
    second = nearby(client, lat=neighbour[0], lng=neighbour[1])
    # Prices, sorting and paging are applied after the cache: same candidate list.
    third = nearby(client, max_price_paise=2000, sort="price", limit=5)
    assert delta(before) == {"miss": 1, "hit": 2}
    assert titles(first) == titles(second) == ["here"]
    assert titles(third) == []
    assert second["items"][0]["distance_m"] > 0  # measured from the searcher, not the cell
    (key,) = [k.decode() for k in redis_client.scan_iter("nearby:*")]
    assert key.startswith(f"nearby:{cell}:")

    before = counts()
    nearby(client, radius_m=2000)  # another radius: another list
    nearby(client, features="CCTV")  # another filter: another list
    nearby(client, lat=19.2, lng=72.9)  # another cell
    assert delta(before) == {"miss": 3}


def test_geo_r1_cached_candidates_are_rechecked_against_the_database(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    switched_off = insert_listing(session_factory, host, *CENTRE, title="a")
    repriced = insert_listing(session_factory, host, *offset(*CENTRE, 100, 0), title="b")
    assert titles(nearby(client)) == ["a", "b"]
    # Change the database behind the cache's back (no outbox events, no invalidation).
    with session_factory() as session:
        spot = session.get(ParkingSpot, switched_off)
        other = session.get(ParkingSpot, repriced)
        assert spot is not None and other is not None
        spot.is_active = False
        other.price_hourly_paise = 9000
        session.commit()
    before = counts()
    body = nearby(client)
    assert delta(before) == {"hit": 1}
    assert titles(body) == ["b"]
    assert body["items"][0]["rate_paise"] == 9000
    assert titles(nearby(client, max_price_paise=6000)) == []
    # A host suspension hides their listings at once, cache or not.
    with session_factory() as session:
        profile = session.get(Host, host)
        assert profile is not None
        profile.verification_status = "SUSPENDED"
        profile.verified_at = None
        session.commit()
    assert titles(nearby(client)) == []


def test_geo_r1_listing_events_make_cached_lists_stale(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    redis_client: Redis,
) -> None:
    nearby(client)  # caches an empty candidate list
    new = insert_listing(session_factory, host, *offset(*CENTRE, 200, 0), title="new")
    # Not a candidate yet: this is the staleness the invalidation removes.
    assert titles(nearby(client)) == []
    with session_factory() as session:
        outbox.publish(session, "listing.activated", {"listing_id": str(new), "host_id": str(host)})
        session.commit()
    assert run_worker(session_factory, redis_client) == 1
    before = counts()
    assert titles(nearby(client)) == ["new"]
    assert delta(before) == {"miss": 1}


def test_listing_changes_through_the_api_bump_their_cells(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    redis_client: Redis,
) -> None:
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    headers, _, listing = live_listing(client, settings, session_factory, admin)
    run_worker(session_factory, redis_client)
    cell = geohash.encode(listing["latitude"], listing["longitude"], 5)
    # created, moderated (approved) and activated
    assert int(redis_client.get(f"nearby:ver:{cell}") or 0) == 3
    client.patch(f"{API}/listings/{listing['id']}", headers=headers, json={"capacity": 4})
    client.post(f"{API}/listings/{listing['id']}/deactivate", headers=headers)
    run_worker(session_factory, redis_client)
    assert int(redis_client.get(f"nearby:ver:{cell}") or 0) == 5
    assert 0 < redis_client.ttl(f"nearby:ver:{cell}") <= 24 * 3600


def test_geo_r1_cached_and_uncached_searches_always_agree(
    client: TestClient,
    database_url: str,
    tmp_path: Path,
    session_factory: sessionmaker[Session],
) -> None:
    rng = random.Random(2026)
    hosts = [
        insert_host(session_factory),
        insert_host(session_factory, status="PENDING", previously_verified=True),
        insert_host(session_factory, status="SUSPENDED", previously_verified=False),
    ]
    for index in range(250):
        hourly = rng.choice([None, 2000, 4000, 8000])
        insert_listing(
            session_factory,
            rng.choice(hosts),
            *offset(*CENTRE, rng.uniform(-3000, 3000), rng.uniform(-3000, 3000)),
            title=f"#{index}",
            parking_type=rng.choice(["OPEN", "COVERED", "UNDERGROUND"]),
            supported_vehicle_types=rng.sample(["BIKE", "CAR", "SUV", "VAN"], rng.randint(1, 3)),
            features=rng.sample(["CCTV", "EV_CHARGING", "GUARD", "LIGHTING"], rng.randint(0, 3)),
            price_hourly_paise=hourly,
            price_daily_paise=rng.choice([None, 30000]) if hourly else 30000,
            is_active=rng.random() < 0.9,
            verification_status=rng.choice(["VERIFIED"] * 8 + ["PENDING", "SUSPENDED"]),
        )
    uncached_settings = make_settings(
        database_url=database_url,
        redis_url="",
        storage_dir=tmp_path / "u",
        private_storage_dir=tmp_path / "p",
    )
    with TestClient(create_app(uncached_settings)) as uncached:
        for _ in range(40):
            north, east = rng.uniform(-2500, 2500), rng.uniform(-2500, 2500)
            lat, lng = offset(*CENTRE, north, east)
            params: dict[str, Any] = {
                "lat": lat,
                "lng": lng,
                "radius_m": rng.choice([300, 800, 1500, 3000]),
                "limit": 100,
                "sort": rng.choice(["distance", "price"]),
            }
            if rng.random() < 0.4:
                params["features"] = rng.choice(["CCTV", "GUARD"])
            if rng.random() < 0.3:
                params["booking_type"] = rng.choice(["HOURLY", "DAILY"])
            if rng.random() < 0.3:
                params["max_price_paise"] = rng.choice([3000, 5000, 35000])
            expected = uncached.get(f"{API}/search/nearby", params=params).json()
            first = nearby(client, **params)
            again = nearby(client, **params)  # from the cache
            assert first["items"] == again["items"] == expected["items"], params
            assert first["total"] == again["total"] == expected["total"]


# ---------- areas not worth caching ----------


def test_large_or_wrapping_areas_skip_the_cache(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for index in range(3):
        insert_listing(session_factory, host, *offset(*CENTRE, index * 100, 0), title=f"#{index}")
    monkeypatch.setattr(geo_service, "MAX_CACHED_CANDIDATES", 2)
    before = counts()
    assert titles(nearby(client)) == ["#0", "#1", "#2"]
    assert delta(before) == {"skipped": 1}
    # A circle across the 180th meridian is searched directly too.
    before = counts()
    nearby(client, lat=0.0, lng=179.999, radius_m=5000)
    assert delta(before) == {"skipped": 1}


# ---------- Redis off or failing (spec 13 fallback) ----------


@pytest.mark.parametrize("redis_url", ["", UNREACHABLE_REDIS_URL])
def test_search_works_without_redis(
    redis_url: str,
    database_url: str,
    tmp_path: Path,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
) -> None:
    insert_listing(session_factory, host, *CENTRE, title="here")
    settings = make_settings(
        database_url=database_url,
        redis_url=redis_url,
        storage_dir=tmp_path / "u",
        private_storage_dir=tmp_path / "p",
    )
    before = counts()
    with TestClient(create_app(settings)) as client:
        assert titles(nearby(client)) == ["here"]
        assert titles(nearby(client)) == ["here"]
        ready = client.get("/readyz").json()
    assert delta(before) == {"bypass": 2}
    assert ready["status"] == "degraded"


def test_failing_redis_is_retried_later_not_on_every_search(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cache = GeoCache(Redis.from_url(UNREACHABLE_REDIS_URL), nearby_ttl_seconds=60)
    assert cache.lookup_candidates("nearby:x:y", ["te7u0"]) is None
    assert cache.lookup_candidates("nearby:x:y", ["te7u0"]) is None
    assert cache.bump("te7u0") is False
    assert cache.get_places("k") is None
    cache.put_places("k", [])
    cache.store_candidates("nearby:x:y", "sig", [])
    assert caplog.text.count("geo.cache_unavailable") == 1


def test_invalidation_handlers_are_registered_and_tolerate_missing_listings(
    session_factory: sessionmaker[Session], redis_client: Redis
) -> None:
    registry = build_registry()
    for topic in (
        "listing.created",
        "listing.updated",
        "listing.activated",
        "listing.deactivated",  # the Booking module listens too (LIST-R4)
        "listing.moderated",
        "availability.changed",
    ):
        handlers = registry.handlers_for(topic)
        assert sum(handler.__name__ == "listing_changed" for handler in handlers) == 1, topic
    cache = GeoCache(redis_client, nearby_ttl_seconds=60)
    with session_factory() as session:
        assert geo_service.invalidate_listing(session, cache, uuid.uuid4()) is False
    assert list(redis_client.scan_iter("nearby:ver:*")) == []


def test_unreadable_cache_entries_are_treated_as_misses(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    redis_client: Redis,
) -> None:
    insert_listing(session_factory, host, *CENTRE, title="here")
    nearby(client)
    (key,) = list(redis_client.scan_iter("nearby:*"))
    redis_client.set(key, b"not json")
    before = counts()
    assert titles(nearby(client)) == ["here"]
    assert delta(before) == {"miss": 1}


def test_every_redis_failure_is_a_bypass_never_an_error() -> None:
    cache = GeoCache(
        Redis.from_url(UNREACHABLE_REDIS_URL), nearby_ttl_seconds=60, retry_redis_after=0
    )
    cache.store_candidates("nearby:x:y", "sig", [uuid.uuid4()])
    assert cache.bump("te7u0") is False
    assert cache.get_places("k") is None
    cache.put_places("k", [{"name": "x"}])
    assert cache.lookup_candidates("nearby:x:y", ["te7u0"]) is None


def test_circles_touching_too_many_cells_are_not_cached() -> None:
    # Far north a 20 km circle spans hundreds of 0.044-degree cells.
    assert geo_service._candidate_plan(geohash.encode(84.0, 10.0, 6), 20_000) is None
