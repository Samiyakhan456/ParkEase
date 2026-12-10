"""Geohash cells and the cache's candidate circle (spec 13, GEO-R1)."""

import math
import random

import pytest

from app.modules.geo import geohash
from app.modules.geo import service as geo_service


@pytest.mark.parametrize(
    ("latitude", "longitude", "cell"),
    [
        (57.64911, 10.40744, "u4pruydqqvj"),  # the reference example
        (42.605, -5.603, "ezs42"),
        (-25.382708, -49.265506, "6gkzwgjzn820"),
        (19.0760, 72.8777, "te7ud2"),
    ],
)
def test_encode_matches_published_values(latitude: float, longitude: float, cell: str) -> None:
    assert geohash.encode(latitude, longitude, len(cell)) == cell
    min_lat, min_lng, max_lat, max_lng = geohash.bounds(cell)
    assert min_lat <= latitude < max_lat
    assert min_lng <= longitude < max_lng
    assert geohash.encode(*geohash.centre(cell), len(cell)) == cell


def test_cell_sizes() -> None:
    assert geohash.cell_size(5) == pytest.approx((0.0439453125, 0.0439453125))
    assert geohash.cell_size(6) == pytest.approx((0.0054931640625, 0.010986328125))


def test_edges_of_the_world_stay_in_range() -> None:
    assert geohash.encode(90, 180, 5) == "zzzzz"
    assert geohash.encode(-90, -180, 5) == "00000"


def test_covering_returns_every_overlapping_cell_once() -> None:
    rng = random.Random(5)
    cells = geohash.covering(19.0, 72.8, 19.13, 72.95, 5)
    assert len(cells) == len(set(cells))
    for _ in range(500):
        point = (rng.uniform(19.0, 19.13), rng.uniform(72.8, 72.95))
        assert geohash.encode(*point, 5) in cells
    for cell in cells:  # and no cell outside the box
        min_lat, min_lng, max_lat, max_lng = geohash.bounds(cell)
        assert max_lat > 19.0 and min_lat <= 19.13
        assert max_lng > 72.8 and min_lng <= 72.95


def test_haversine_of_one_degree_on_the_equator() -> None:
    assert geohash.haversine_m(0, 0, 0, 1) == pytest.approx(111_195.08, abs=0.1)


def _random_point_within(
    rng: random.Random, lat: float, lng: float, radius_m: float
) -> tuple[float, float]:
    distance = radius_m * math.sqrt(rng.random())
    bearing = rng.uniform(0, 2 * math.pi)
    north, east = distance * math.cos(bearing), distance * math.sin(bearing)
    return lat + north / 111_320, lng + east / (111_320 * math.cos(math.radians(lat)))


@pytest.mark.parametrize("radius_m", [50, 1000, 5000, 20_000])
def test_candidate_circle_holds_everything_any_searcher_in_the_cell_can_find_GEO_R1(
    radius_m: int,
) -> None:
    """Whoever searches from anywhere in a cell, every listing within their radius lies in the
    cached candidate circle, and its invalidation cell is among those the entry watches."""
    rng = random.Random(radius_m)
    for _ in range(25):
        searcher = (rng.uniform(18.9, 19.3), rng.uniform(72.75, 73.05))
        cell = geohash.encode(*searcher, geo_service.CACHE_PRECISION)
        plan = geo_service._candidate_plan(cell, radius_m)
        assert plan is not None
        circle, cells = plan
        min_lat, min_lng, max_lat, max_lng = geohash.bounds(cell)
        for _ in range(40):
            origin = (rng.uniform(min_lat, max_lat), rng.uniform(min_lng, max_lng))
            target = _random_point_within(rng, *origin, radius_m * 0.995)
            reach = geohash.haversine_m(circle.latitude, circle.longitude, *target)
            assert reach <= circle.radius_m
            assert geohash.encode(*target, geo_service.VERSION_PRECISION) in cells


def test_no_candidate_circle_across_the_antimeridian() -> None:
    assert geo_service._candidate_plan(geohash.encode(0, 179.999, 6), 5000) is None
    assert geo_service._candidate_plan(geohash.encode(0, -179.999, 6), 5000) is None
