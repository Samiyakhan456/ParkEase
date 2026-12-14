"""Seed data (spec 21.1): `make seed`, or
`python -m scripts.seed [--listings N] [--hosts N] [--days N] [--drivers N] [--no-activity]`.

About 20 verified hosts and 10,000 listings around SEED_CENTER_LAT/LNG (default Mumbai), with a
realistic mix of types, vehicles, features, prices and capacities; about 95% are live. Then
`scripts/seed_activity.py`: the demo accounts (an admin, a host with a gate and scanner, a
driver), about 50 drivers and four weeks of bookings, payments, entries and exits, reviews,
disputes, payouts and risk flags, made by the real services (`--no-activity` skips them).
Further admins come from `make create-admin`.

* Idempotent and deterministic: a fixed random seed and name-based ids, so a second run
  inserts nothing and every run produces the same data.
* Seed accounts cannot sign in: their password hash is of a random value nobody knows.
* Rows are bulk-inserted (no audit rows or outbox events: nobody did anything to audit). The
  search cache cells of new listings are invalidated afterwards.
* Everything is synthetic: around Mumbai the listings cluster on real neighbourhoods so the
  map looks plausible, but titles, addresses and hosts are made up (DECISIONS D31).
"""

import argparse
import json
import math
import random
import secrets
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import Settings, get_settings
from app.core.crypto import FieldCipher
from app.core.db import make_engine
from app.core.redis import make_redis
from app.modules.geo import geohash
from app.modules.geo.cache import GeoCache
from app.modules.geo.service import VERSION_PRECISION
from app.modules.host.models import Host
from app.modules.identity.models import User, UserRole
from app.modules.identity.passwords import hash_password
from app.modules.listing.models import ParkingSpot

RANDOM_SEED = 20261211
NAMESPACE = uuid.UUID("5d1f7a2e-1b55-4c4e-9a43-6d8b1a9a0c11")
SEEDED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
MUMBAI = (19.0760, 72.8777)
BATCH = 1000


@dataclass(frozen=True)
class Hub:
    name: str
    latitude: float
    longitude: float
    pincode: str | None
    spread_m: float  # standard deviation; points stay within two of them
    weight: float  # share of listings
    price_factor: float


# Neighbourhood centres and spreads chosen so that every point a listing can land on (up to two
# spreads out) is on land: each area was sampled out to 2.1 spreads against the water colour
# of OpenStreetMap's standard tiles, and centres were moved inland until no sample was water.
MUMBAI_HUBS = (
    Hub("Fort", 18.9330, 72.8345, "400001", 300, 4, 1.6),
    Hub("Colaba", 18.9159, 72.8268, "400005", 160, 2, 1.5),
    Hub("Churchgate", 18.9341, 72.8277, "400020", 200, 2, 1.6),
    Hub("Grant Road", 18.9625, 72.8205, "400007", 300, 2, 1.3),
    Hub("Mumbai Central", 18.9710, 72.8215, "400008", 350, 3, 1.3),
    Hub("Byculla", 18.9785, 72.8340, "400027", 400, 3, 1.2),
    Hub("Lower Parel", 18.9965, 72.8300, "400013", 400, 4, 1.5),
    Hub("Worli", 19.0116, 72.8242, "400018", 250, 3, 1.5),
    Hub("Prabhadevi", 19.0152, 72.8313, "400025", 300, 2, 1.4),
    Hub("Dadar", 19.0195, 72.8440, "400014", 450, 4, 1.3),
    Hub("Matunga", 19.0278, 72.8559, "400019", 400, 2, 1.2),
    Hub("Mahim", 19.0403, 72.8439, "400016", 300, 2, 1.2),
    Hub("Sion", 19.0420, 72.8620, "400022", 400, 2, 1.1),
    Hub("Wadala", 19.0189, 72.8620, "400031", 400, 2, 1.0),
    Hub("Bandra West", 19.0637, 72.8383, "400050", 320, 5, 1.5),
    Hub("Bandra Kurla Complex", 19.0672, 72.8636, "400051", 400, 4, 1.6),
    Hub("Khar West", 19.0715, 72.8375, "400052", 350, 3, 1.4),
    Hub("Santacruz", 19.0807, 72.8416, "400054", 400, 3, 1.3),
    Hub("Vile Parle", 19.0990, 72.8475, "400057", 400, 3, 1.2),
    Hub("Juhu", 19.1047, 72.8357, "400049", 200, 2, 1.4),
    Hub("Andheri West", 19.1369, 72.8335, "400058", 500, 5, 1.2),
    Hub("Andheri East", 19.1142, 72.8686, "400069", 600, 6, 1.2),
    Hub("Jogeshwari", 19.1380, 72.8500, "400060", 400, 2, 1.0),
    Hub("Goregaon", 19.1667, 72.8497, "400062", 500, 4, 1.0),
    Hub("Malad", 19.1870, 72.8480, "400064", 500, 4, 1.0),
    Hub("Kandivali", 19.2053, 72.8538, "400067", 450, 3, 0.95),
    Hub("Borivali", 19.2309, 72.8520, "400092", 450, 3, 0.95),
    Hub("Kurla", 19.0700, 72.8829, "400070", 450, 3, 1.0),
    Hub("Chembur", 19.0620, 72.8990, "400071", 500, 3, 1.0),
    Hub("Ghatkopar", 19.0857, 72.9089, "400077", 500, 4, 1.0),
    Hub("Powai", 19.1135, 72.9105, "400076", 330, 4, 1.2),
    Hub("Vikhroli", 19.1058, 72.9254, "400083", 380, 2, 0.95),
    Hub("Bhandup", 19.1459, 72.9350, "400078", 400, 2, 0.9),
    Hub("Mulund", 19.1720, 72.9560, "400080", 450, 3, 0.9),
    Hub("Thane West", 19.2012, 72.9568, "400601", 450, 4, 0.9),
    Hub("Vashi", 19.0774, 73.0035, "400703", 450, 3, 0.85),
    Hub("Nerul", 19.0355, 73.0191, "400706", 450, 2, 0.8),
    Hub("Kharghar", 19.0487, 73.0693, "410210", 350, 2, 0.75),
)

STREETS = (
    "Station Road",
    "Main Road",
    "Link Road",
    "Market Road",
    "Church Road",
    "Temple Road",
    "Hill Road",
    "Lake Road",
    "Cross Road",
    "Gulmohar Lane",
    "Nehru Road",
    "Tilak Road",
)
TITLES = {
    "OPEN": ("Open parking", "Driveway space", "Compound parking", "Open lot", "Society compound"),
    "COVERED": ("Covered parking", "Stilt parking", "Covered bay", "Building stilt slot"),
    "UNDERGROUND": ("Basement parking", "Underground slot", "Office basement", "Mall basement"),
}
VEHICLE_MIXES = (
    (("CAR",), 40),
    (("CAR", "SUV"), 25),
    (("BIKE",), 12),
    (("BIKE", "CAR"), 10),
    (("CAR", "SUV", "VAN"), 8),
    (("BIKE", "CAR", "SUV"), 5),
)
# (probability for OPEN, COVERED, UNDERGROUND)
FEATURE_ODDS = {
    "CCTV": (0.45, 0.65, 0.85),
    "LIGHTING": (0.55, 0.75, 0.95),
    "SECURITY": (0.30, 0.40, 0.45),
    "GUARD": (0.25, 0.35, 0.60),
    "GATED_ACCESS": (0.25, 0.50, 0.55),
    "EV_CHARGING": (0.04, 0.08, 0.15),
}
TYPE_INDEX = {"OPEN": 0, "COVERED": 1, "UNDERGROUND": 2}
FEATURE_WORDS = {
    "CCTV": "CCTV",
    "LIGHTING": "good lighting",
    "SECURITY": "security patrols",
    "GUARD": "a guard on duty",
    "GATED_ACCESS": "a gated entrance",
    "EV_CHARGING": "EV charging",
}


VEHICLE_WORDS = {"BIKE": "bikes", "CAR": "cars", "SUV": "SUVs", "VAN": "vans"}


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


@dataclass(frozen=True)
class SeedReport:
    hosts: int
    hosts_new: int
    listings: int
    listings_new: int
    live: int


def _id(kind: str, index: int) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"parkease-seed:{kind}:{index}")


def _generic_hubs(rng: random.Random, centre: tuple[float, float]) -> tuple[Hub, ...]:
    """For a centre other than Mumbai: 30 areas within about 12 km."""
    hubs = []
    for index in range(30):
        distance = 12_000 * math.sqrt(rng.random())
        bearing = rng.uniform(0, 2 * math.pi)
        lat, lng = _move(centre, distance * math.cos(bearing), distance * math.sin(bearing))
        hubs.append(Hub(f"Area {index + 1}", lat, lng, None, 600, rng.uniform(1, 4), 1.0))
    return tuple(hubs)


def _move(origin: tuple[float, float], north_m: float, east_m: float) -> tuple[float, float]:
    lat = origin[0] + north_m / 110_650
    lng = origin[1] + east_m / (111_320 * math.cos(math.radians(origin[0])))
    return lat, lng


def _scatter(rng: random.Random, hub: Hub) -> tuple[float, float]:
    while True:
        north, east = rng.gauss(0, hub.spread_m), rng.gauss(0, hub.spread_m)
        if math.hypot(north, east) <= 2 * hub.spread_m:
            lat, lng = _move((hub.latitude, hub.longitude), north, east)
            return round(lat, 6), round(lng, 6)


def _round_to(value: float, step: int) -> int:
    return max(step, round(value / step) * step)


def _choose[T](rng: random.Random, options: Sequence[tuple[T, float]]) -> T:
    return rng.choices([option for option, _ in options], [w for _, w in options])[0]


def _listing(rng: random.Random, index: int, hub: Hub, host_id: uuid.UUID) -> dict[str, Any]:
    parking_type = _choose(rng, [("OPEN", 45), ("COVERED", 35), ("UNDERGROUND", 20)])
    street = rng.choice(STREETS)
    vehicles = list(_choose(rng, VEHICLE_MIXES))
    column = TYPE_INDEX[parking_type]
    features = [name for name, odds in FEATURE_ODDS.items() if rng.random() < odds[column]]
    if parking_type != "OPEN":
        features.append("COVERED")

    # Rupees per hour for a car; bikes pay a third; covered and basement spaces a little more.
    rupees = rng.uniform(25, 80) * hub.price_factor * (1, 1.15, 1.25)[column]
    if vehicles == ["BIKE"]:
        rupees /= 3
    hourly = _round_to(rupees, 5) * 100
    daily = _round_to(hourly / 100 * rng.uniform(7, 10), 10) * 100
    monthly = _round_to(daily / 100 * rng.uniform(18, 24), 100) * 100
    offers_hourly = rng.random() < 0.92
    offers_daily = not offers_hourly or rng.random() < 0.6
    offers_monthly = rng.random() < 0.3

    if column == 0:
        capacity = _choose(rng, [(1, 55), (rng.randint(2, 4), 30), (rng.randint(5, 20), 15)])
    elif column == 1:
        capacity = _choose(rng, [(1, 50), (rng.randint(2, 6), 35), (rng.randint(7, 40), 15)])
    else:
        capacity = _choose(rng, [(1, 25), (rng.randint(2, 10), 35), (rng.randint(11, 120), 40)])

    status = _choose(rng, [("live", 955), ("pending", 20), ("off", 15), ("rejected", 10)])
    lat, lng = _scatter(rng, hub)
    city = "Mumbai" if hub.pincode else "City"
    words = [FEATURE_WORDS[f] for f in features if f in FEATURE_WORDS]
    spaces = "1 space" if capacity == 1 else f"{capacity} spaces"
    description = f"{spaces} for {_and([VEHICLE_WORDS[v] for v in vehicles])}." + (
        f" With {_and(words)}." if words else ""
    )
    return {
        "id": _id("listing", index),
        "host_id": host_id,
        "title": f"{rng.choice(TITLES[parking_type])} on {street}, {hub.name}",
        "description": description,
        "location": f"SRID=4326;POINT({lng} {lat})",
        "place_ref": None,
        "formatted_address": f"Plot {rng.randint(1, 400)}, {street}, {hub.name}, {city}"
        + (f" {hub.pincode}" if hub.pincode else ""),
        "address_components": {
            "street": street,
            "area": hub.name,
            "city": city,
            **({"postcode": hub.pincode, "state": "Maharashtra"} if hub.pincode else {}),
        },
        "price_hourly_paise": hourly if offers_hourly else None,
        "price_daily_paise": daily if offers_daily else None,
        "price_monthly_paise": monthly if offers_monthly else None,
        "parking_type": parking_type,
        "supported_vehicle_types": vehicles,
        "features": features,
        "capacity": capacity,
        "is_active": status == "live",
        "verification_status": {"rejected": "REJECTED", "pending": "PENDING"}.get(
            status, "VERIFIED"
        ),
        "moderation_reason": "The photos do not show the space." if status == "rejected" else None,
        "created_at": SEEDED_AT - timedelta(minutes=rng.randint(0, 180 * 24 * 60)),
    }


def _hosts(count: int, cipher: FieldCipher) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    unusable = hash_password(secrets.token_urlsafe(32))  # nobody knows it: no sign-in
    users, hosts = [], []
    for index in range(1, count + 1):
        user_id = _id("host-user", index)
        users.append(
            {
                "id": user_id,
                "name": f"Seed host {index:02d}",
                "email": f"seed-host-{index:02d}@seed.parkease.invalid",
                "password_hash": unusable,
            }
        )
        bank = {
            "account_holder_name": f"Seed host {index:02d}",
            "account_number": f"{900000000000 + index}",
            "ifsc": "SEED0000001",
        }
        hosts.append(
            {
                "id": _id("host", index),
                "user_id": user_id,
                "verification_status": "VERIFIED",
                "identity_number_enc": cipher.encrypt(f"SEEDID{index:06d}"),
                "bank_account_reference_enc": cipher.encrypt(
                    json.dumps(bank, sort_keys=True, separators=(",", ":"))
                ),
                "ownership_declaration": True,
                "ownership_declaration_text": "Synthetic seed host: owns the listed spaces.",
                "verified_at": SEEDED_AT,
            }
        )
    return users, hosts


def _batches[T](items: list[T]) -> Iterator[list[T]]:
    for start in range(0, len(items), BATCH):
        yield items[start : start + BATCH]


def seed(
    engine: Engine,
    settings: Settings,
    *,
    hosts: int = 20,
    listings: int = 10_000,
    cache: GeoCache | None = None,
) -> SeedReport:
    rng = random.Random(RANDOM_SEED)  # noqa: S311 (synthetic data, reproducible on purpose)
    centre = (settings.seed_center_lat, settings.seed_center_lng)
    hubs = MUMBAI_HUBS if centre == MUMBAI else _generic_hubs(rng, centre)
    users, host_rows = _hosts(hosts, FieldCipher.from_settings(settings))
    # A few large operators and many small hosts.
    host_weights = [1 / (rank + 1) ** 0.8 for rank in range(hosts)]
    rows = []
    for index in range(listings):
        hub = _choose(rng, [(hub, hub.weight) for hub in hubs])
        host_id = host_rows[rng.choices(range(hosts), host_weights)[0]]["id"]
        rows.append(_listing(rng, index, hub, host_id))

    with engine.begin() as connection:
        connection.execute(pg_insert(User).values(users).on_conflict_do_nothing())
        connection.execute(
            pg_insert(UserRole)
            .values([{"user_id": u["id"], "role": r} for u in users for r in ("DRIVER", "HOST")])
            .on_conflict_do_nothing()
        )
        new_hosts = connection.execute(
            pg_insert(Host).values(host_rows).on_conflict_do_nothing().returning(Host.id)
        ).all()
        existing: set[uuid.UUID] = set()
        for batch in _batches(rows):
            ids = [row["id"] for row in batch]
            existing.update(
                connection.execute(select(ParkingSpot.id).where(ParkingSpot.id.in_(ids))).scalars()
            )
        fresh = [row for row in rows if row["id"] not in existing]
        for batch in _batches(fresh):
            connection.execute(insert(ParkingSpot), batch)
        connection.execute(text("ANALYZE parking_spots"))
        live = sum(
            connection.scalar(
                select(func.count(ParkingSpot.id)).where(
                    ParkingSpot.id.in_([row["id"] for row in batch]),
                    ParkingSpot.is_active.is_(True),
                )
            )
            or 0
            for batch in _batches(rows)
        )
    if cache is not None:
        for cell in {_cell(row["location"]) for row in fresh}:
            cache.bump(cell)
    return SeedReport(
        hosts=hosts,
        hosts_new=len(new_hosts),
        listings=listings,
        listings_new=len(fresh),
        live=live,
    )


def _cell(location: str) -> str:
    lng, lat = location.removeprefix("SRID=4326;POINT(").removesuffix(")").split()
    return geohash.encode(float(lat), float(lng), VERSION_PRECISION)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Seed hosts, listings and activity (idempotent).")
    parser.add_argument("--hosts", type=int, default=20)
    parser.add_argument("--listings", type=int, default=10_000)
    parser.add_argument("--days", type=int, default=28, help="days of activity to replay")
    parser.add_argument("--drivers", type=int, default=50)
    parser.add_argument("--no-activity", action="store_true", help="hosts and listings only")
    parser.add_argument(
        "--hide-scanner-key",
        action="store_true",
        help="do not print the demo gate's scanner key (a deployment, whose logs must hold no "
        "secrets; the host makes a key on host/gates.html instead; D91)",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = make_engine(settings.database_url)
    redis_client = make_redis(settings.redis_url)
    try:
        report = seed(
            engine,
            settings,
            hosts=args.hosts,
            listings=args.listings,
            cache=GeoCache(redis_client, nearby_ttl_seconds=settings.nearby_cache_ttl_seconds),
        )
        activity = None
        if not args.no_activity:
            from scripts.seed_activity import seed_activity  # needs the listings above

            activity = seed_activity(
                engine,
                settings,
                GeoCache(redis_client, nearby_ttl_seconds=settings.nearby_cache_ttl_seconds),
                days=args.days,
                drivers=args.drivers,
            )
    finally:
        engine.dispose()
        if redis_client is not None:
            redis_client.close()
    print(
        f"Hosts: {report.hosts} ({report.hosts_new} new). "
        f"Listings: {report.listings} ({report.listings_new} new), {report.live} live, "
        f"around {settings.seed_center_lat}, {settings.seed_center_lng}."
    )
    if activity is None:
        return
    statuses = ", ".join(f"{status} {count}" for status, count in activity.bookings.items())
    disputes = ", ".join(f"{status} {count}" for status, count in activity.disputes.items())
    print(
        ("Activity: replayed now. " if activity.seeded else "Activity: already seeded. ")
        + f"In the database: {sum(activity.bookings.values())} bookings ({statuses}). "
        f"Reviews: {activity.reviews}. Disputes: {disputes or 'none'}. "
        f"Risk flags: {activity.risk_flags}. Payouts: {activity.payouts}."
    )
    if activity.refused:
        print(
            "Refused while replaying (expected now and then): "
            + ", ".join(f"{reason} {count}" for reason, count in sorted(activity.refused.items()))
        )
    if activity.scanner_key and args.hide_scanner_key:
        print("Scanner key for the demo gate: not shown (make one on host/gates.html).")
    elif activity.scanner_key:
        print(
            "Scanner key for the demo gate (shown once; the scanner page asks for it): "
            + activity.scanner_key
        )


if __name__ == "__main__":
    main()
