"""Load test (spec 16.1): 50 virtual users against a running, seeded stack, 70% search / 20%
listing detail / 10% booking + payment + scan, with p50/p95/p99 per request and against the
targets. Standard library only (no Locust: DECISIONS D77). Against the seeded stack:

    SEARCH_REQUESTS_PER_MINUTE=100000 API_PORT=8001 make up
    make seed
    API_PORT=8001 make loadtest

Set-up (before the clock starts) writes straight to the stack's database, as `make
create-scanner` would: `--users` driver accounts (load-test emails on parkease.test, random
passwords nobody knows, bearer tokens minted with the stack's JWT secret) and a scanner at each
of `--listings` live listings found through search. Each booking takes a listing of its own
from that pool, starting two minutes ahead, so it can be scanned in at once; when the pool is
used up the remaining "booking" picks are counted as skipped. Tokens and scanner keys stay in
this process's memory: nothing is printed or written to disk.

Each virtual user keeps one HTTP connection (like a browser), picks a task by weight and then
waits `--think` seconds (uniform range) before the next. A booking task is: POST /bookings,
POST /payments/intents, the mock gateway's "pay" (it posts the provider webhook to the API),
GET /bookings/{id} until CONFIRMED, GET /bookings/{id}/qr, POST /access/scan.

The mock gateway call stands in for the payment provider, so it is reported but left out of
"standard API" (spec 16.1 excludes provider latency).
"""

import argparse
import http.client
import json
import os
import random
import secrets
import statistics
import threading
import time
import urllib.parse
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from scripts.bench_search import AREAS, new_nearby, percentile, repeated_nearby, viewport

TARGETS_MS = {"search": 500.0, "standard API": 300.0, "scan": 300.0}
SEARCH = ("search nearby", "search bbox")
PROVIDER = ("mock gateway pay",)
SCAN = ("access scan",)


@dataclass
class Prepared:
    tokens: list[str]
    scanners: list[tuple[str, str]]  # (listing id, scanner key), one booking each
    listing_ids: list[str]


@dataclass
class Stats:
    latencies: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    tasks: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, name: str, ms: float, ok: bool) -> None:
        with self.lock:
            if ok:
                self.latencies[name].append(ms)
            else:
                self.errors[name] += 1

    def count(self, task: str) -> None:
        with self.lock:
            self.tasks[task] += 1


# ---------- set-up ----------


def live_listings(base: str, wanted: int) -> list[str]:
    """Live listings that take hourly car bookings, found the way a driver finds them."""
    found: dict[str, None] = {}
    client = Client(base, "")
    for lat, lng in AREAS:
        for offset in range(0, 300, 100):
            params = {
                "min_lat": f"{lat - 0.03:.5f}",
                "min_lng": f"{lng - 0.03:.5f}",
                "max_lat": f"{lat + 0.03:.5f}",
                "max_lng": f"{lng + 0.03:.5f}",
                "vehicle_type": "CAR",
                "booking_type": "HOURLY",
                "limit": "100",
                "offset": str(offset),
            }
            status, body = client.call("GET", "/search/bbox?" + urllib.parse.urlencode(params))
            if status != 200:
                raise SystemExit(f"Search failed with {status}: is the rate limit raised?")
            for item in body["items"]:
                found[item["id"]] = None
            if len(body["items"]) < 100:
                break
    ids = list(found)
    random.Random(3).shuffle(ids)  # noqa: S311 (test traffic)
    if len(ids) < wanted:
        raise SystemExit(f"Only {len(ids)} live listings found: run `make seed` first.")
    return ids


def prepare(base: str, database_url: str, users: int, listings: int) -> Prepared:
    os.environ["DATABASE_URL"] = database_url
    from sqlalchemy import select

    from app.core.auth import create_access_token
    from app.core.config import get_settings
    from app.core.db import make_engine, make_session_factory
    from app.modules.access import service as access_service
    from app.modules.booking.models import Booking
    from app.modules.identity.models import User, UserRole
    from app.modules.identity.passwords import hash_password

    settings = get_settings()
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    run = uuid.uuid4().hex[:8]
    with session_factory() as session:  # listings still busy from an earlier run are left out
        busy = {
            str(spot)
            for spot in session.scalars(
                select(Booking.spot_id).where(
                    Booking.end_time > datetime.now(UTC),
                    Booking.status.in_(("PENDING", "CONFIRMED", "CHECKED_IN")),
                )
            )
        }
    ids = [i for i in live_listings(base, listings + 200 + len(busy)) if i not in busy]
    if len(ids) < listings + 200:
        raise SystemExit(f"Only {len(ids)} free listings: wait for earlier bookings to end.")
    tokens = []
    with session_factory() as session:
        password = hash_password(secrets.token_urlsafe(24))  # nobody knows it
        for n in range(users):
            user_id = uuid.uuid4()
            session.add(
                User(
                    id=user_id,
                    name=f"Load test {n + 1}",
                    email=f"loadtest-{run}-{n + 1}@parkease.test",
                    password_hash=password,
                    status="ACTIVE",
                    roles=[UserRole(role="DRIVER")],
                )
            )
            tokens.append(create_access_token(user_id, settings.jwt_secret, timedelta(hours=2))[0])
        session.commit()
    scanners = []
    with session_factory() as session:
        for listing_id in ids[:listings]:
            device = access_service.create_scanner_for_listing(
                session, uuid.UUID(listing_id), "Load test gate", f"Load test {run}"
            )
            scanners.append((listing_id, device.api_key))
    engine.dispose()
    return Prepared(tokens=tokens, scanners=scanners, listing_ids=ids[listings:] + ids[:listings])


# ---------- the virtual users ----------


class Client:
    """One keep-alive HTTP connection, reopened after an error."""

    def __init__(self, base: str, token: str) -> None:
        parsed = urllib.parse.urlsplit(base)
        self._host, self._port = parsed.hostname or "127.0.0.1", parsed.port or 80
        self._token = token
        self._connection: http.client.HTTPConnection | None = None

    def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        sent = {"Accept": "application/json", **(headers or {})}
        if self._token:
            sent["Authorization"] = f"Bearer {self._token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        for attempt in (1, 2):
            if self._connection is None:
                self._connection = http.client.HTTPConnection(self._host, self._port, timeout=30)
            try:
                self._connection.request(method, "/api/v1" + path, body=data, headers=sent)
                response = self._connection.getresponse()
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
            except (OSError, http.client.HTTPException, ValueError):
                self._connection.close()
                self._connection = None
                if attempt == 2:
                    return 0, None
        return 0, None


class VirtualUser:
    def __init__(
        self,
        base: str,
        token: str,
        prepared: Prepared,
        pool: list[tuple[str, str]],
        pool_lock: threading.Lock,
        stats: Stats,
        seed: int,
    ) -> None:
        self.client = Client(base, token)
        self.scanner = Client(base, "")  # the gate's phone, with its own connection
        self.prepared = prepared
        self.pool = pool
        self.pool_lock = pool_lock
        self.stats = stats
        self.rng = random.Random(seed)  # noqa: S311 (test traffic)
        self.searches = [repeated_nearby(self.rng), new_nearby(self.rng), viewport(self.rng)]

    def timed(
        self, name: str, method: str, path: str, ok: tuple[int, ...] = (200,), **kwargs: Any
    ) -> tuple[int, Any]:
        started = time.perf_counter()
        status, body = self.client.call(method, path, **kwargs)
        self.stats.record(name, (time.perf_counter() - started) * 1000, status in ok)
        return status, body

    def search(self) -> None:
        path, params = self.rng.choice(self.searches)()
        name = "search nearby" if path.endswith("nearby") else "search bbox"
        query = urllib.parse.urlencode(params)
        self.timed(name, "GET", f"{path}?{query}", headers={"X-Search-Session": "load-test-run"})

    def listing_detail(self) -> None:
        listing_id = self.rng.choice(self.prepared.listing_ids)
        self.timed("listing detail", "GET", f"/listings/{listing_id}")

    def book_pay_scan(self) -> None:
        with self.pool_lock:
            picked = self.pool.pop() if self.pool else None
        if picked is None:
            self.stats.count("booking skipped (pool used up)")
            return
        listing_id, scanner_key = picked
        start = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=2)
        status, booking = self.timed(
            "booking create",
            "POST",
            "/bookings",
            ok=(201,),
            body={
                "listing_id": listing_id,
                "booking_type": "HOURLY",
                "start_time": start.isoformat(),
                "end_time": (start + timedelta(hours=1)).isoformat(),
                "vehicle_type": "CAR",
            },
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        if status != 201:
            return
        booking_id = booking["id"]
        status, intent = self.timed(
            "payment intent",
            "POST",
            "/payments/intents",
            ok=(200, 201),
            body={"booking_id": booking_id},
        )
        if status not in (200, 201):
            return
        transaction = intent["provider_transaction_id"]
        self.timed(
            "mock gateway pay",
            "POST",
            f"/dev/mock-gateway/{transaction}/complete?outcome=success",
            body={},
        )
        deadline = time.monotonic() + 30
        while True:
            status, current = self.timed("booking status", "GET", f"/bookings/{booking_id}")
            if status == 200 and current["status"] == "CONFIRMED":
                break
            if time.monotonic() > deadline:
                self.stats.record("booking confirmed in time", 0, False)
                return
            time.sleep(0.2)
        status, qr = self.timed("qr pass", "GET", f"/bookings/{booking_id}/qr")
        if status != 200:
            return
        started = time.perf_counter()
        status, answer = self.scanner.call(
            "POST",
            "/access/scan",
            body={"token": qr["token"], "action": "ENTRY", "request_id": str(uuid.uuid4())},
            headers={"X-Scanner-Key": scanner_key},
        )
        granted = status == 200 and bool(answer and answer.get("access_granted"))
        self.stats.record("access scan", (time.perf_counter() - started) * 1000, granted)
        self.stats.count("booking + scan completed" if granted else "booking + scan refused")

    def run(self, until: float, think: tuple[float, float], weights: tuple[int, int, int]) -> None:
        tasks = [
            ("search", self.search),
            ("listing detail", self.listing_detail),
            ("booking + payment + scan", self.book_pay_scan),
        ]
        while time.monotonic() < until:
            name, task = self.rng.choices(tasks, weights=weights)[0]
            self.stats.count(name)
            task()
            time.sleep(self.rng.uniform(*think))


# ---------- report ----------


def line(name: str, values: list[float], errors: int, target: float | None = None) -> str:
    if not values:
        return f"{name:<26} n=    0  errors={errors}"
    p95 = percentile(values, 0.95)
    verdict = "" if target is None else ("  MET" if p95 < target else "  MISSED")
    return (
        f"{name:<26} n={len(values):>5}  errors={errors:<3} "
        f"p50={statistics.median(values):7.1f}  p95={p95:7.1f}  p99={percentile(values, 0.99):7.1f}"
        f"  max={max(values):7.1f} ms"
        + (f"  target p95 < {target:.0f} ms{verdict}" if target else "")
    )


def report(stats: Stats, seconds: float) -> dict[str, Any]:
    groups = {
        "search": [n for n in stats.latencies if n in SEARCH],
        "standard API": [n for n in stats.latencies if n not in SEARCH + PROVIDER + SCAN],
        "scan": [n for n in stats.latencies if n in SCAN],
    }
    total = sum(len(v) for v in stats.latencies.values())
    print(f"\n{total} requests in {seconds:.0f} s ({total / seconds:.1f} req/s)")
    print("Tasks:", ", ".join(f"{k} {v}" for k, v in sorted(stats.tasks.items())))
    print("\nBy request:")
    names = sorted(set(stats.latencies) | set(stats.errors))
    for name in names:
        print(line(name, stats.latencies.get(name, []), stats.errors.get(name, 0)))
    print("\nAgainst the targets (spec 16.1):")
    summary: dict[str, Any] = {"seconds": round(seconds), "requests": total, "groups": {}}
    for group, members in groups.items():
        values = [ms for n in members for ms in stats.latencies[n]]
        errors = sum(stats.errors.get(n, 0) for n in members)
        print(line(group, values, errors, TARGETS_MS[group]))
        if values:
            summary["groups"][group] = {
                "n": len(values),
                "errors": errors,
                "p50": round(statistics.median(values), 1),
                "p95": round(percentile(values, 0.95), 1),
                "p99": round(percentile(values, 0.99), 1),
            }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Load test (spec 16.1).")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--database-url",
        default="postgresql+psycopg://parkease:parkease@localhost:5432/parkease",
        help="the stack's database, for the set-up only",
    )
    parser.add_argument("--users", type=int, default=50, help="concurrent virtual users")
    parser.add_argument("--seconds", type=float, default=180)
    parser.add_argument("--listings", type=int, default=1200, help="bookable listings to prepare")
    parser.add_argument("--think", type=float, nargs=2, default=(0.5, 1.5), metavar=("MIN", "MAX"))
    parser.add_argument(
        "--weights",
        type=int,
        nargs=3,
        default=(70, 20, 10),
        metavar=("SEARCH", "DETAIL", "BOOKING"),
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    print(f"Preparing {args.users} users and {args.listings} bookable listings...")
    prepared = prepare(base, args.database_url, args.users, args.listings)
    stats, pool, pool_lock = Stats(), list(prepared.scanners), threading.Lock()
    print(
        f"{args.users} virtual users for {args.seconds:.0f} s, think {args.think[0]}-"
        f"{args.think[1]} s, mix {args.weights[0]}/{args.weights[1]}/{args.weights[2]}, {base}"
    )
    until = time.monotonic() + args.seconds
    users = [
        VirtualUser(base, token, prepared, pool, pool_lock, stats, seed=n)
        for n, token in enumerate(prepared.tokens)
    ]
    threads = [
        threading.Thread(target=u.run, args=(until, tuple(args.think), tuple(args.weights)))
        for u in users
    ]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    summary = report(stats, time.monotonic() - started)
    failed = sum(stats.errors.values())
    if failed:
        raise SystemExit(f"{failed} requests failed.")
    print("\n" + json.dumps(summary))


if __name__ == "__main__":
    main()
