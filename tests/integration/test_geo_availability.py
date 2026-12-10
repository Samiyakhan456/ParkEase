"""GEO-F10: search with an availability window (spec 8.4), and the mandatory check (spec 18
item 7) that the availability filter agrees with the booking algorithm on random data."""

import contextlib
import random
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.availability.models import AvailabilityBlock, AvailabilityRule
from app.modules.geo.models import SearchEvent
from tests.factories import (
    bearer,
    book,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    offset,
    window,
)

API = "/api/v1"
CENTRE = (19.0760, 72.8777)


def search(client: TestClient, path: str = "nearby", **params: Any) -> Any:
    if path == "nearby":
        params = {"lat": CENTRE[0], "lng": CENTRE[1], "radius_m": 3000, "limit": 100} | params
    else:
        params = {
            "min_lat": CENTRE[0] - 0.05,
            "min_lng": CENTRE[1] - 0.05,
            "max_lat": CENTRE[0] + 0.05,
            "max_lng": CENTRE[1] + 0.05,
            "limit": 100,
        } | params
    return client.get(f"{API}/search/{path}", params=params)


def found(client: TestClient, start: datetime, end: datetime, path: str = "nearby") -> set[str]:
    response = search(client, path, start=start.isoformat(), end=end.isoformat())
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


def block(
    session_factory: sessionmaker[Session], spot: uuid.UUID, start: datetime, end: datetime
) -> None:
    with session_factory() as session:
        session.add(AvailabilityBlock(spot_id=spot, period=Range(start, end, bounds="[)")))
        session.commit()


def opening_hours(
    session_factory: sessionmaker[Session], spot: uuid.UUID, rules: list[tuple[int, int, int]]
) -> None:
    with session_factory() as session:
        session.add_all(
            AvailabilityRule(spot_id=spot, day_of_week=day, start_minute=start, end_minute=end)
            for day, start, end in rules
        )
        session.commit()


@pytest.mark.parametrize("path", ["nearby", "bbox"])
def test_a_window_hides_full_closed_and_blocked_listings_GEO_F10(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    path: str,
) -> None:
    host = insert_host(session_factory)

    def spot(title: str, **attributes: Any) -> uuid.UUID:
        return insert_listing(
            session_factory, host, *offset(*CENTRE, 100, 0), title=title, **attributes
        )

    free = spot("free")
    full = spot("full")
    half_full = spot("half full", capacity=2)
    blocked = spot("blocked")
    closed = spot("closed")
    lapsed = spot("lapsed hold")
    start, end = window(frozen_clock)  # Friday 17:30-19:30 in India
    driver = bearer(settings, create_user(session_factory))
    for taken in (full, half_full):
        assert book(client, driver, taken, start, end).status_code == 201
    block(session_factory, blocked, start + timedelta(hours=1), end + timedelta(hours=5))
    # Friday until 18:00, and all day on Monday.
    opening_hours(session_factory, closed, [(4, 8 * 60, 18 * 60), (0, 0, 24 * 60)])
    insert_booking(
        session_factory,
        lapsed,
        create_user(session_factory),
        start,
        end,
        status="PENDING",
        reserved_until=frozen_clock - timedelta(minutes=1),
    )

    ids = {str(free), str(half_full), str(lapsed)}
    assert found(client, start, end, path) == ids
    # Without a window every live listing shows, and a later window that avoids the
    # bookings, the block and the closing time shows them all again.
    response = search(client, path)
    assert len(response.json()["items"]) == 6
    monday = start + timedelta(days=3, hours=-6)  # Monday 11:30 in India
    assert len(found(client, monday, monday + timedelta(hours=2), path)) == 6


def test_the_window_keeps_the_other_filters_and_is_logged_GEO_F10(
    client: TestClient,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    host = insert_host(session_factory)
    insert_listing(session_factory, host, *CENTRE, title="car", supported_vehicle_types=["CAR"])
    bike = insert_listing(
        session_factory, host, *CENTRE, title="bike", supported_vehicle_types=["BIKE"]
    )
    start, end = window(frozen_clock)
    response = search(client, start=start.isoformat(), end=end.isoformat(), vehicle_type="BIKE")
    assert [item["id"] for item in response.json()["items"]] == [str(bike)]
    with session_factory() as session:
        logged = session.query(SearchEvent).one()
        assert logged.filters["start"] == "2026-12-11T12:00:00Z"
        assert logged.filters["end"] == "2026-12-11T14:00:00Z"


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"start": "2026-12-11T12:00:00Z"}, "VALIDATION_ERROR"),  # end missing
        ({"end": "2026-12-11T12:00:00Z"}, "VALIDATION_ERROR"),
        ({"start": "2026-12-11T12:00:00", "end": "2026-12-11T14:00:00"}, "VALIDATION_ERROR"),
        ({"start": "2026-12-11T14:00:00Z", "end": "2026-12-11T12:00:00Z"}, "INVALID_TIME_RANGE"),
        ({"start": "2026-12-09T12:00:00Z", "end": "2026-12-09T14:00:00Z"}, "INVALID_TIME_RANGE"),
        ({"start": "2026-12-11T12:00:00Z", "end": "2028-01-20T12:00:00Z"}, "INVALID_TIME_RANGE"),
    ],
)
def test_bad_windows_are_refused_GEO_F10(
    client: TestClient, frozen_clock: datetime, params: dict[str, str], code: str
) -> None:
    for path in ("nearby", "bbox"):
        response = search(client, path, **params)
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_search_and_booking_agree_on_random_data_GEO_F10(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    seed: int,
) -> None:
    """Random listings, hours, blocks and bookings in every status; for random windows, the
    listings a search returns are exactly those where a booking succeeds."""
    rng = random.Random(seed)
    host = insert_host(session_factory)
    horizon = frozen_clock + timedelta(hours=1)

    def moment() -> datetime:  # on a 30-minute grid over the next three days
        return horizon + timedelta(minutes=30 * rng.randrange(0, 144))

    spots: list[uuid.UUID] = []
    for number in range(12):
        capacity = rng.choice([1, 1, 2, 3])
        spot = insert_listing(
            session_factory,
            host,
            *offset(*CENTRE, rng.uniform(-900, 900), rng.uniform(-900, 900)),
            title=f"spot {number}",
            capacity=capacity,
        )
        spots.append(spot)
        if rng.random() < 0.4:
            opening_hours(
                session_factory,
                spot,
                [(weekday, 6 * 60, 22 * 60) for weekday in range(7) if rng.random() < 0.8],
            )
        if rng.random() < 0.3:
            start = moment()
            block(session_factory, spot, start, start + timedelta(hours=rng.randint(1, 8)))
        for _ in range(rng.randint(0, 5)):
            start = moment()
            status = rng.choice(["PENDING", "PENDING", "CONFIRMED", "CHECKED_IN", "CANCELLED"])
            lapsed = status == "PENDING" and rng.random() < 0.4
            with contextlib.suppress(IntegrityError):  # that slot is already held then: skip
                insert_booking(
                    session_factory,
                    spot,
                    create_user(session_factory),
                    start,
                    start + timedelta(hours=rng.randint(1, 6)),
                    status=status,
                    slot_index=rng.randint(1, capacity),
                    reserved_until=(
                        frozen_clock + (-1 if lapsed else 1) * timedelta(minutes=5)
                        if status == "PENDING"
                        else None
                    ),
                )

    checked = 0
    for _ in range(6):
        start = moment()
        end = start + timedelta(hours=rng.randint(1, 8))
        listed = found(client, start, end)
        driver = bearer(settings, create_user(session_factory))  # 12 bookings: under the limit
        bookable = set()
        for spot in spots:
            response = book(client, driver, spot, start, end)
            assert response.status_code in (201, 409), response.text
            if response.status_code == 201:
                bookable.add(str(spot))
                # Give the space back so the next window sees the same data.
                cancel = client.post(
                    f"{API}/bookings/{response.json()['id']}/cancel", headers=driver
                )
                assert cancel.status_code == 200
        assert listed == bookable, (start, end)
        checked += len(bookable)
    assert checked > 0  # the data is not trivially empty
