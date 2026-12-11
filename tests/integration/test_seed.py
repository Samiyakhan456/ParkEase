"""The seed script (spec 21.1): idempotent, deterministic, realistic and searchable."""

from collections import Counter

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.crypto import FieldCipher
from app.modules.geo.cache import GeoCache
from app.modules.geo.geohash import haversine_m
from app.modules.host.models import Host
from app.modules.identity.models import User
from app.modules.identity.passwords import verify_password
from app.modules.listing.models import ParkingSpot
from scripts import seed as seed_script
from scripts.seed import MUMBAI_HUBS, seed


def spots(session_factory: sessionmaker[Session]) -> list[ParkingSpot]:
    with session_factory() as session:
        return list(session.execute(select(ParkingSpot)).scalars())


def test_seed_is_idempotent_and_deterministic(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    first = seed(engine, settings, hosts=5, listings=400)
    assert (first.hosts_new, first.listings_new) == (5, 400)
    snapshot = {(s.id, s.title, s.price_hourly_paise, s.latitude) for s in spots(session_factory)}
    again = seed(engine, settings, hosts=5, listings=400)
    assert (again.hosts_new, again.listings_new) == (0, 0)
    assert again.live == first.live
    assert {(s.id, s.title, s.price_hourly_paise, s.latitude) for s in spots(session_factory)} == (
        snapshot
    )
    # More listings later only adds the new ones.
    assert seed(engine, settings, hosts=5, listings=450).listings_new == 50


def test_seeded_listings_are_realistic(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    report = seed(engine, settings, hosts=8, listings=1500)
    rows = spots(session_factory)
    assert 0.92 < report.live / len(rows) < 0.98
    types = Counter(row.parking_type for row in rows)
    assert set(types) == {"OPEN", "COVERED", "UNDERGROUND"}
    assert types["OPEN"] > types["COVERED"] > types["UNDERGROUND"]
    hourly = [row.price_hourly_paise for row in rows if row.price_hourly_paise]
    assert min(hourly) >= 1000 and max(hourly) <= 20_000  # Rs 10 to Rs 200 an hour
    assert all(price % 500 == 0 for price in hourly)  # whole Rs 5 steps
    assert sum(1 for row in rows if row.price_hourly_paise is None) > 0  # daily/monthly only
    assert sum(1 for row in rows if "EV_CHARGING" in row.features) > 0
    assert all("COVERED" in row.features for row in rows if row.parking_type != "OPEN")
    assert max(row.capacity for row in rows if row.parking_type == "UNDERGROUND") > 20
    assert len({row.host_id for row in rows}) == 8
    # Every listing lies within two spreads of a Mumbai neighbourhood centre.
    for row in rows:
        nearest = min(
            haversine_m(row.latitude, row.longitude, hub.latitude, hub.longitude) / hub.spread_m
            for hub in MUMBAI_HUBS
        )
        assert nearest <= 2.01
    assert all(row.formatted_address and "Mumbai" in row.formatted_address for row in rows)


def test_seed_hosts_are_verified_and_cannot_sign_in(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    seed(engine, settings, hosts=3, listings=10)
    cipher = FieldCipher.from_settings(settings)
    with session_factory() as session:
        hosts = list(session.execute(select(Host)).scalars())
        users = list(session.execute(select(User)).scalars())
    assert {host.verification_status for host in hosts} == {"VERIFIED"}
    assert all(host.identity_number_enc for host in hosts)
    assert cipher.decrypt(hosts[0].identity_number_enc or b"").startswith("SEEDID")
    for user in users:
        assert user.email is not None and user.email.endswith("@seed.parkease.invalid")
        for guess in ("", "password", "seed", user.email):
            assert not verify_password(user.password_hash, guess)


def test_seeded_listings_are_found_by_search(
    engine: Engine, settings: Settings, client: TestClient, redis_client: Redis
) -> None:
    client.get("/api/v1/search/nearby", params={"lat": 19.0595, "lng": 72.8365})  # warm cache
    seed(
        engine, settings, hosts=4, listings=600, cache=GeoCache(redis_client, nearby_ttl_seconds=60)
    )
    # The seed invalidated the cached (empty) list around Bandra West.
    body = client.get(
        "/api/v1/search/nearby", params={"lat": 19.0595, "lng": 72.8365, "limit": 100}
    ).json()
    assert body["total"] > 0
    assert all(
        "Bandra West" in item["title"] or item["distance_m"] <= 1000 for item in body["items"]
    )
    viewport = client.get(
        "/api/v1/search/bbox",
        params={"min_lat": 18.9, "min_lng": 72.8, "max_lat": 19.3, "max_lng": 73.1, "limit": 100},
    ).json()
    assert viewport["total"] > 550


def test_seed_works_around_another_city(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    delhi = settings.model_copy(update={"seed_center_lat": 28.6139, "seed_center_lng": 77.2090})
    seed(engine, delhi, hosts=3, listings=200)
    for row in spots(session_factory):
        assert haversine_m(28.6139, 77.2090, row.latitude, row.longitude) < 14_000
        assert row.formatted_address is not None and "Mumbai" not in row.formatted_address


def test_seed_command_line(
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clean_db: None,
) -> None:
    monkeypatch.setattr(seed_script, "get_settings", lambda: settings)
    seed_script.main(["--hosts", "2", "--listings", "25", "--no-activity"])
    output = capsys.readouterr().out
    assert "Hosts: 2 (2 new). Listings: 25 (25 new)" in output
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM parking_spots")).scalar() == 25
