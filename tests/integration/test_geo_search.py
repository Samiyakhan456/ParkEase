"""Geo discovery (spec 8.4, mandatory test 7): radius and bounding-box correctness against
known coordinates, distance ordering, live-only results, filters, price ranking, pagination,
validation, search_events (GEO-R2), rate limits, and spatial index use."""

import random
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.main import create_app
from app.modules.geo.geohash import haversine_m
from app.modules.geo.models import SearchEvent
from app.modules.host import service as host_service
from app.modules.host.models import Host
from app.modules.host.service import HostStanding
from tests.conftest import make_settings
from tests.factories import bearer, create_user, insert_host, insert_listing, offset

API = "/api/v1"
CENTRE = (19.0760, 72.8777)  # Mumbai (the default map centre)


def nearby(client: TestClient, **params: Any) -> dict[str, Any]:
    params.setdefault("lat", CENTRE[0])
    params.setdefault("lng", CENTRE[1])
    response = client.get(f"{API}/search/nearby", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def bbox(client: TestClient, box: tuple[float, float, float, float], **params: Any) -> Any:
    min_lat, min_lng, max_lat, max_lng = box
    response = client.get(
        f"{API}/search/bbox",
        params={"min_lat": min_lat, "min_lng": min_lng, "max_lat": max_lat, "max_lng": max_lng}
        | params,
    )
    assert response.status_code == 200, response.text
    return response.json()


def titles(body: dict[str, Any]) -> list[str]:
    return [item["title"] for item in body["items"]]


@pytest.fixture
def host(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


# ---------- radius and box against known coordinates ----------


def test_geo_f3_radius_includes_exactly_the_listings_within_it(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    for north, east in [(0, 100), (500, 0), (-700, 0), (0, -950), (0, 1060), (1100, 0), (-2000, 0)]:
        insert_listing(
            session_factory, host, *offset(*CENTRE, north, east), title=f"{north}/{east}"
        )
    body = nearby(client, radius_m=1000)
    assert set(titles(body)) == {"0/100", "500/0", "-700/0", "0/-950"}
    assert body["total"] == 4
    assert body["radius_m"] == 1000
    assert body["origin"] == {"latitude": CENTRE[0], "longitude": CENTRE[1]}
    for item in body["items"]:
        expected = haversine_m(*CENTRE, item["latitude"], item["longitude"])
        assert item["distance_m"] == pytest.approx(expected, rel=0.006, abs=1)
    # The default radius is 1,000 m (spec 2.3).
    assert nearby(client)["radius_m"] == 1000
    assert len(nearby(client, radius_m=2500)["items"]) == 7


def test_geo_distances_match_known_landmarks(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    # Gateway of India to Chhatrapati Shivaji Maharaj Terminus: about 2.0 km (spheroid).
    gateway, terminus = (18.921984, 72.834654), (18.939738, 72.835540)
    insert_listing(session_factory, host, *terminus, title="CSMT")
    body = nearby(client, lat=gateway[0], lng=gateway[1], radius_m=3000)
    assert body["items"][0]["distance_m"] == pytest.approx(1966, abs=10)
    assert nearby(client, lat=gateway[0], lng=gateway[1], radius_m=1900)["items"] == []


def test_geo_f11_results_are_nearest_first(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    rng = random.Random(7)
    for index in range(40):
        point = offset(*CENTRE, rng.uniform(-1800, 1800), rng.uniform(-1800, 1800))
        insert_listing(session_factory, host, *point, title=f"spot {index}")
    items = nearby(client, radius_m=3000, limit=100)["items"]
    assert len(items) == 40
    distances = [item["distance_m"] for item in items]
    assert distances == sorted(distances)
    reference = sorted(items, key=lambda i: haversine_m(*CENTRE, i["latitude"], i["longitude"]))
    # The spheroid and the sphere may swap two listings a metre apart, no more.
    assert [round(i["distance_m"] / 20) for i in reference] == [
        round(d / 20) for d in sorted(distances)
    ]


def test_geo_f4_box_includes_exactly_the_listings_inside(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    box = (19.06, 72.86, 19.09, 72.90)
    inside = [(19.061, 72.861), (19.089, 72.899), (19.075, 72.88)]
    outside = [(19.0595, 72.88), (19.0905, 72.88), (19.075, 72.8595), (19.075, 72.9005)]
    for index, point in enumerate(inside):
        insert_listing(session_factory, host, *point, title=f"in {index}")
    for index, point in enumerate(outside):
        insert_listing(session_factory, host, *point, title=f"out {index}")
    body = bbox(client, box)
    assert set(titles(body)) == {"in 0", "in 1", "in 2"}
    # GEO-F2: distances count from the viewport centre.
    assert body["origin"] == {"latitude": 19.075, "longitude": 72.88}
    assert body["radius_m"] is None
    assert body["items"][0]["title"] == "in 2"
    assert body["items"][0]["distance_m"] == 0


# ---------- only live listings (LIST-R2, HOST-R3, HOST-R4) ----------


@pytest.mark.parametrize(
    ("host_status", "previously_verified", "shown"),
    [
        ("VERIFIED", True, True),
        ("PENDING", True, True),  # HOST-R3: re-verifying after a change
        ("UNDER_REVIEW", True, True),
        ("PENDING", False, False),
        ("UNDER_REVIEW", False, False),
        ("SUSPENDED", False, False),  # HOST-R4
        ("REJECTED", False, False),
    ],
)
def test_geo_search_shows_listings_only_of_hosts_in_good_standing_LIST_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host_status: str,
    previously_verified: bool,
    shown: bool,
) -> None:
    host_id = insert_host(
        session_factory, status=host_status, previously_verified=previously_verified
    )
    insert_listing(session_factory, host_id, *CENTRE, title="theirs")
    assert ("theirs" in titles(nearby(client))) is shown
    assert ("theirs" in titles(bbox(client, (19.07, 72.87, 19.08, 72.88)))) is shown


@pytest.mark.parametrize(
    ("is_active", "status"),
    [(False, "VERIFIED"), (True, "PENDING"), (True, "REJECTED"), (True, "SUSPENDED")],
)
def test_geo_search_excludes_listings_that_are_off_or_not_approved_LIST_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    is_active: bool,
    status: str,
) -> None:
    insert_listing(session_factory, host, *CENTRE, title="live")
    insert_listing(
        session_factory,
        host,
        *CENTRE,
        title="hidden",
        is_active=is_active,
        verification_status=status,
    )
    assert titles(nearby(client)) == ["live"]
    assert titles(bbox(client, (19.07, 72.87, 19.08, 72.88))) == ["live"]


@pytest.mark.parametrize(
    "status", ["NOT_SUBMITTED", "PENDING", "UNDER_REVIEW", "VERIFIED", "REJECTED", "SUSPENDED"]
)
@pytest.mark.parametrize("previously_verified", [True, False])
def test_hidden_hosts_are_exactly_those_whose_listings_may_not_stay_live(
    session_factory: sessionmaker[Session], status: str, previously_verified: bool
) -> None:
    host_id = insert_host(session_factory, status=status, previously_verified=previously_verified)
    with session_factory() as session:
        host = session.get(Host, host_id)
        assert host is not None
        standing = HostStanding(
            host_id, host.user_id, status, previously_verified=host.verified_at is not None
        )
        hidden = host_id in host_service.host_ids_hiding_listings(session)
    if status == "NOT_SUBMITTED":  # cannot have switched a listing on
        assert not hidden
    else:
        assert hidden is not standing.listings_may_stay_live


# ---------- filters (GEO-F6..F9) and price ranking (GEO-F12) ----------


def test_geo_f7_f9_type_vehicle_and_feature_filters(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    def add(title: str, **attributes: Any) -> None:
        insert_listing(session_factory, host, *offset(*CENTRE, 100, 0), title=title, **attributes)

    add("open car", features=["CCTV"])
    add("covered bike", parking_type="COVERED", supported_vehicle_types=["BIKE"])
    add(
        "underground suv ev",
        parking_type="UNDERGROUND",
        supported_vehicle_types=["CAR", "SUV"],
        features=["EV_CHARGING", "CCTV", "GUARD"],
    )
    add("open van gated", supported_vehicle_types=["VAN"], features=["GATED_ACCESS", "CCTV"])

    assert set(titles(nearby(client, parking_type="COVERED"))) == {"covered bike"}
    assert set(titles(nearby(client, parking_type=["COVERED", "UNDERGROUND"]))) == {
        "covered bike",
        "underground suv ev",
    }
    assert set(titles(nearby(client, vehicle_type="SUV"))) == {"underground suv ev"}
    assert set(titles(nearby(client, vehicle_type="CAR"))) == {"open car", "underground suv ev"}
    # GEO-F8: every requested feature must be present.
    assert set(titles(nearby(client, features="CCTV"))) == {
        "open car",
        "underground suv ev",
        "open van gated",
    }
    assert set(titles(nearby(client, features=["CCTV", "EV_CHARGING"]))) == {"underground suv ev"}
    assert titles(nearby(client, features=["EV_CHARGING", "GATED_ACCESS"])) == []
    # Filters combine.
    assert titles(nearby(client, parking_type="OPEN", features="GATED_ACCESS")) == [
        "open van gated"
    ]


def test_geo_f6_price_filter_uses_the_booking_types_rate(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    def add(title: str, hourly: int | None, daily: int | None) -> None:
        insert_listing(
            session_factory,
            host,
            *CENTRE,
            title=title,
            price_hourly_paise=hourly,
            price_daily_paise=daily,
        )

    add("cheap hourly", 2000, None)
    add("dear hourly, cheap daily", 9000, 30000)
    add("daily only", None, 50000)

    # Without a booking type every listing shows, and prices compare against the hourly rate.
    assert set(titles(nearby(client))) == {"cheap hourly", "dear hourly, cheap daily", "daily only"}
    assert titles(nearby(client, max_price_paise=5000)) == ["cheap hourly"]
    assert titles(nearby(client, min_price_paise=5000)) == ["dear hourly, cheap daily"]
    # With one, only listings offering it, compared against its rate.
    daily = nearby(client, booking_type="DAILY")
    assert set(titles(daily)) == {"dear hourly, cheap daily", "daily only"}
    assert daily["booking_type"] == "DAILY"
    assert {i["title"]: i["rate_paise"] for i in daily["items"]} == {
        "dear hourly, cheap daily": 30000,
        "daily only": 50000,
    }
    assert titles(nearby(client, booking_type="DAILY", max_price_paise=40000)) == [
        "dear hourly, cheap daily"
    ]
    assert titles(nearby(client, booking_type="MONTHLY")) == []
    # Inclusive bounds.
    assert titles(nearby(client, min_price_paise=2000, max_price_paise=2000)) == ["cheap hourly"]


def test_geo_f12_price_sort_is_cheapest_first_then_nearest(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    insert_listing(
        session_factory, host, *offset(*CENTRE, 800, 0), title="far cheap", price_hourly_paise=1000
    )
    insert_listing(
        session_factory, host, *offset(*CENTRE, 100, 0), title="near dear", price_hourly_paise=8000
    )
    insert_listing(
        session_factory, host, *offset(*CENTRE, 300, 0), title="mid cheap", price_hourly_paise=1000
    )
    insert_listing(
        session_factory,
        host,
        *offset(*CENTRE, 50, 0),
        title="no hourly rate",
        price_hourly_paise=None,
        price_daily_paise=40000,
    )
    assert titles(nearby(client, sort="price")) == [
        "mid cheap",
        "far cheap",
        "near dear",
        "no hourly rate",
    ]
    assert titles(nearby(client))[0] == "no hourly rate"  # nearest
    assert titles(nearby(client, sort="price", booking_type="DAILY")) == ["no hourly rate"]
    box = (19.07, 72.87, 19.09, 72.89)
    assert titles(bbox(client, box, sort="price"))[:2] == ["mid cheap", "far cheap"]


# ---------- pagination ----------


def test_pagination_walks_every_result_once(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    for index in range(23):
        insert_listing(session_factory, host, *offset(*CENTRE, index * 20, 0), title=f"#{index}")
    seen: list[str] = []
    for page_offset in (0, 10, 20):
        body = nearby(client, limit=10, offset=page_offset)
        assert body["total"] == 23
        assert (body["limit"], body["offset"]) == (10, page_offset)
        seen += titles(body)
    assert seen == [f"#{index}" for index in range(23)]
    past_the_end = nearby(client, limit=10, offset=40)
    assert past_the_end["items"] == []
    assert past_the_end["total"] == 23
    assert nearby(client, lat=19.3, offset=10)["total"] == 0  # nothing there at all
    assert nearby(client, limit=100)["total"] == 23


def test_results_carry_what_a_card_shows_and_nothing_private(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    insert_listing(
        session_factory,
        host,
        *CENTRE,
        title="With photos",
        photos=2,
        formatted_address="Linking Road, Bandra West",
        features=["CCTV"],
        capacity=3,
    )
    insert_listing(session_factory, host, *offset(*CENTRE, 50, 0), title="No photos")
    items = {item["title"]: item for item in nearby(client)["items"]}
    with_photos = items["With photos"]
    assert with_photos["photo_url"].startswith("/media/listings/")
    assert items["No photos"]["photo_url"] is None
    assert with_photos["formatted_address"] == "Linking Road, Bandra West"
    assert with_photos["capacity"] == 3
    assert with_photos["rate_paise"] == 5000
    assert with_photos["currency"] == "INR"
    for private in ("host_id", "is_active", "verification_status", "moderation_reason"):
        assert private not in with_photos


# ---------- validation ----------


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"lat": 91, "lng": 72}, "INVALID_LOCATION"),
        ({"lat": 19, "lng": -180.5}, "INVALID_LOCATION"),
        ({"lat": "nan", "lng": 72}, "VALIDATION_ERROR"),
        ({"lng": None}, "VALIDATION_ERROR"),
        ({"radius_m": 20_001}, "VALIDATION_ERROR"),
        ({"radius_m": 0}, "VALIDATION_ERROR"),
        ({"limit": 101}, "VALIDATION_ERROR"),
        ({"offset": -1}, "VALIDATION_ERROR"),
        ({"min_price_paise": 5000, "max_price_paise": 4000}, "VALIDATION_ERROR"),
        ({"parking_type": "ROOFTOP"}, "VALIDATION_ERROR"),
        ({"sort": "rating"}, "VALIDATION_ERROR"),
        # Unknown parameters are refused rather than silently ignored. (The availability
        # window, GEO-F10, is tested in test_geo_availability.py.)
        ({"available_from": "2026-12-20T10:00:00Z"}, "VALIDATION_ERROR"),
    ],
)
def test_nearby_rejects_bad_parameters(
    client: TestClient, params: dict[str, Any], code: str
) -> None:
    query = {
        key: value
        for key, value in ({"lat": CENTRE[0], "lng": CENTRE[1]} | params).items()
        if value is not None
    }
    response = client.get(f"{API}/search/nearby", params=query)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize(
    ("box", "code"),
    [
        ((19.1, 72.8, 19.0, 72.9), "VALIDATION_ERROR"),  # min above max
        ((19.0, 72.9, 19.1, 72.9), "VALIDATION_ERROR"),  # zero width
        ((18.0, 72.0, 19.5, 72.5), "VALIDATION_ERROR"),  # more than one degree tall
        ((19.0, 72.0, 19.5, 73.01), "VALIDATION_ERROR"),  # more than one degree wide
        ((-91.0, 72.0, -90.5, 72.5), "INVALID_LOCATION"),
    ],
)
def test_bbox_rejects_bad_boxes(
    client: TestClient, box: tuple[float, float, float, float], code: str
) -> None:
    min_lat, min_lng, max_lat, max_lng = box
    response = client.get(
        f"{API}/search/bbox",
        params={"min_lat": min_lat, "min_lng": min_lng, "max_lat": max_lat, "max_lng": max_lng},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code


# ---------- search_events (GEO-R2) ----------


def events(session_factory: sessionmaker[Session]) -> list[SearchEvent]:
    with session_factory() as session:
        return list(session.execute(select(SearchEvent).order_by(SearchEvent.id)).scalars())


def test_geo_r2_each_search_writes_a_search_event(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
) -> None:
    insert_listing(session_factory, host, *CENTRE)
    driver = create_user(session_factory)
    session_header = {"X-Search-Session": "3f2b9c1e-0d4a-4c55-9b1e-2a7f00c0ffee"}
    client.get(
        f"{API}/search/nearby",
        params={
            "lat": 19.076049,
            "lng": 72.877711,
            "radius_m": 1500,
            "features": "CCTV",
            "booking_type": "HOURLY",
            "max_price_paise": 9000,
        },
        headers=session_header | bearer(settings, driver),
    )
    client.get(
        f"{API}/search/bbox",
        params={"min_lat": 19.07, "min_lng": 72.87, "max_lat": 19.08, "max_lng": 72.88},
        headers=session_header,
    )
    first, second = events(session_factory)
    assert first.session_id == session_header["X-Search-Session"]
    assert first.user_id == driver
    assert (first.lat, first.lng) == (19.076, 72.878)  # rounded to about 110 m
    assert first.radius_m == 1500
    assert first.filters == {
        "kind": "nearby",
        "features": ["CCTV"],
        "booking_type": "HOURLY",
        "max_price_paise": 9000,
        "sort": "distance",
    }
    assert first.results_count == 0  # the listing has no CCTV
    assert second.user_id is None
    assert second.radius_m is None
    assert second.filters is not None
    assert second.filters["kind"] == "bbox"
    assert second.filters["bbox"] == [72.87, 19.07, 72.88, 19.08]
    assert second.results_count == 1
    assert (second.lat, second.lng) == (19.075, 72.875)


def test_geo_r2_later_pages_and_bad_session_headers(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    nearby(client, offset=20)  # the next page of a search already counted
    bbox(client, (19.07, 72.87, 19.08, 72.88), offset=20)
    assert events(session_factory) == []
    for header in ("short", "has spaces in it", "x" * 65, "<script>"):
        client.get(
            f"{API}/search/nearby",
            params={"lat": CENTRE[0], "lng": CENTRE[1]},
            headers={"X-Search-Session": header},
        )
    recorded = events(session_factory)
    assert len(recorded) == 4
    assert {row.session_id for row in recorded} == {None}


# ---------- rate limit and index use ----------


def test_search_is_rate_limited_per_ip(
    database_url: str, tmp_path: Any, redis_client: Any, clean_db: None
) -> None:
    settings = make_settings(
        database_url=database_url,
        search_requests_per_minute=3,
        storage_dir=tmp_path / "u",
        private_storage_dir=tmp_path / "p",
    )
    with TestClient(create_app(settings)) as client:
        statuses = [
            client.get(f"{API}/search/nearby", params={"lat": 19.07, "lng": 72.87}).status_code
            for _ in range(3)
        ]
        limited = client.get(
            f"{API}/search/bbox",
            params={"min_lat": 19.0, "min_lng": 72.8, "max_lat": 19.1, "max_lng": 72.9},
        )
    assert statuses == [200, 200, 200]
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert int(limited.headers["Retry-After"]) >= 1


def test_search_queries_use_the_spatial_indexes(
    client: TestClient, engine: Engine, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    rng = random.Random(3)
    for _ in range(300):  # spread over about 16 km x 16 km, so a small area is selective
        insert_listing(
            session_factory,
            host,
            *offset(*CENTRE, rng.uniform(-8000, 8000), rng.uniform(-8000, 8000)),
        )
    with engine.begin() as connection:
        connection.execute(text("ANALYZE parking_spots"))
    captured: list[tuple[str, Any]] = []

    def capture(_conn: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        if "FROM parking_spots" in statement and ("ST_DWithin" in statement or "&&" in statement):
            captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        # The app has its own engine: run the same searches through a client on this engine.
        client.app.state.engine = engine  # type: ignore[attr-defined]
        client.app.state.session_factory = session_factory  # type: ignore[attr-defined]
        nearby(client, radius_m=500)
        bbox(client, (19.07, 72.87, 19.08, 72.88))
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    radius_sql = next(s for s in captured if "ST_DWithin" in s[0])
    box_sql = next(s for s in captured if "&&" in s[0])
    with engine.connect() as connection:
        for (statement, parameters), index_name in [
            (radius_sql, "parking_spots_location_gix"),
            (box_sql, "parking_spots_location_geom_gix"),
        ]:
            plan = connection.exec_driver_sql("EXPLAIN " + statement, parameters).scalars().all()
            assert any(index_name in line for line in plan), "\n".join(plan)
