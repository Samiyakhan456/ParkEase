"""Search latency benchmark (Gate 3 exit criterion: "search p95 measured").

Sends searches to a running API over HTTP from a few threads and reports p50/p95/p99 per
scenario. Standard library only. Against the seeded stack:

    SEARCH_REQUESTS_PER_MINUTE=100000 API_PORT=8001 make up
    make seed
    API_PORT=8001 make bench

Scenarios (fixed random seed, so runs are comparable):
* nearby, repeated areas: 25 places searched over and over, so the Redis candidate cache
  answers most of them (GEO-R1);
* nearby, new areas: a fresh random point each time around the seeded neighbourhoods, radius
  500 m to 3 km, some with filters, so most miss the cache;
* map area (bbox): random viewports of about 3 x 4 km to 6 x 8 km, some with filters.

Every first-page search writes a `search_events` row, as a real one would. The full load test
(spec 16.1, with bookings and scans) comes in Gate 8.
"""

import argparse
import json
import math
import random
import statistics
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

Request = tuple[str, dict[str, str]]

# Centres of a spread of the seeded neighbourhoods (scripts/seed.py).
AREAS = [
    (18.9330, 72.8345),
    (18.9785, 72.8340),
    (19.0116, 72.8242),
    (19.0195, 72.8440),
    (19.0420, 72.8620),
    (19.0637, 72.8383),
    (19.0672, 72.8636),
    (19.0990, 72.8475),
    (19.1369, 72.8335),
    (19.1142, 72.8686),
    (19.1667, 72.8497),
    (19.2053, 72.8538),
    (19.0700, 72.8829),
    (19.0857, 72.9089),
    (19.1135, 72.9105),
    (19.1720, 72.9560),
    (19.2012, 72.9568),
    (19.0774, 73.0035),
    (19.0355, 73.0191),
]
FILTERS: list[dict[str, str]] = [
    {},
    {},
    {"parking_type": "COVERED"},
    {"features": "CCTV", "vehicle_type": "CAR"},
    {"sort": "price", "booking_type": "HOURLY"},
    {"max_price_paise": "6000"},
]


@dataclass
class Result:
    name: str
    latencies_ms: list[float]
    errors: int
    seconds: float


def jitter(rng: random.Random, lat: float, lng: float, metres: float) -> tuple[float, float]:
    north, east = rng.uniform(-metres, metres), rng.uniform(-metres, metres)
    return lat + north / 110_650, lng + east / (111_320 * math.cos(math.radians(lat)))


def repeated_nearby(rng: random.Random) -> Callable[[], Request]:
    places = [jitter(rng, *rng.choice(AREAS), 400) for _ in range(25)]

    def make() -> Request:
        lat, lng = rng.choice(places)
        return "/search/nearby", {"lat": f"{lat:.5f}", "lng": f"{lng:.5f}", "radius_m": "1000"}

    return make


def new_nearby(rng: random.Random) -> Callable[[], Request]:
    def make() -> Request:
        lat, lng = jitter(rng, *rng.choice(AREAS), 1500)
        radius = rng.choice(["500", "1000", "2000", "3000"])
        params = {"lat": f"{lat:.5f}", "lng": f"{lng:.5f}", "radius_m": radius}
        return "/search/nearby", params | rng.choice(FILTERS)

    return make


def viewport(rng: random.Random) -> Callable[[], Request]:
    def make() -> Request:
        lat, lng = jitter(rng, *rng.choice(AREAS), 1000)
        half_lat, half_lng = rng.uniform(0.014, 0.028), rng.uniform(0.018, 0.036)
        params = {
            "min_lat": f"{lat - half_lat:.5f}",
            "min_lng": f"{lng - half_lng:.5f}",
            "max_lat": f"{lat + half_lat:.5f}",
            "max_lng": f"{lng + half_lng:.5f}",
        }
        return "/search/bbox", params | rng.choice(FILTERS)

    return make


def timed_get(url: str) -> tuple[float, bool]:
    request = urllib.request.Request(  # noqa: S310 (the operator's own API URL)
        url, headers={"Accept": "application/json", "X-Search-Session": "bench-search-run"}
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            json.loads(response.read())
            ok = response.status == 200
    except (OSError, ValueError):
        ok = False
    return (time.perf_counter() - started) * 1000, ok


def run(name: str, base: str, make: Callable[[], Request], count: int, threads: int) -> Result:
    urls = []
    for _ in range(count):
        path, params = make()
        urls.append(f"{base}/api/v1{path}?{urllib.parse.urlencode(params)}")
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        outcomes = list(pool.map(timed_get, urls))
    return Result(
        name=name,
        latencies_ms=[ms for ms, ok in outcomes if ok],
        errors=sum(1 for _, ok in outcomes if not ok),
        seconds=time.perf_counter() - started,
    )


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1)]


def report(result: Result) -> str:
    values = result.latencies_ms
    if not values:
        return f"{result.name:<24} all {result.errors} requests failed"
    return (
        f"{result.name:<24} n={len(values):>5}  errors={result.errors:<3} "
        f"p50={statistics.median(values):6.1f} ms  p95={percentile(values, 0.95):6.1f} ms  "
        f"p99={percentile(values, 0.99):6.1f} ms  max={max(values):6.1f} ms  "
        f"{len(values) / result.seconds:6.1f} req/s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Search latency benchmark (Gate 3).")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=1000, help="per scenario")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--warmup", type=int, default=50)
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    rng = random.Random(7)  # noqa: S311 (reproducible test traffic)
    scenarios = [
        ("nearby, repeated areas", repeated_nearby(rng)),
        ("nearby, new areas", new_nearby(rng)),
        ("map area (bbox)", viewport(rng)),
    ]
    warmup = random.Random(1)  # noqa: S311
    run("warm-up", base, new_nearby(warmup), args.warmup, args.threads)
    print(f"{args.requests} requests per scenario, {args.threads} threads, {base}")
    failed = False
    for name, make in scenarios:
        result = run(name, base, make, args.requests, args.threads)
        failed = failed or result.errors > 0
        print(report(result))
    if failed:
        raise SystemExit("Some requests failed: is the rate limit raised and the stack seeded?")


if __name__ == "__main__":
    main()
