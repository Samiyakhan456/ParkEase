"""Concurrency (spec 10, mandatory test 1): many drivers booking the same space at the same
moment, through a real uvicorn server and real PostgreSQL, released together by a barrier.

- capacity 1: exactly one booking succeeds, the other 99 get 409 NO_AVAILABILITY;
- capacity 3: exactly three succeed, on three different spaces;
- races with reservation expiry and with cancellation never leave two bookings on one space.
"""

import json
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.analytics import AnalyticsEvent
from app.core.config import Settings
from app.modules.booking import service as booking_service
from app.modules.booking.models import HOLDING_STATUSES, Booking
from tests.factories import (
    bearer,
    booking_body,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    window,
)

PARALLEL = 100
Reply = tuple[int, dict[str, Any]]


@pytest.fixture
def server(app: FastAPI) -> Iterator[str]:
    """The app on a real HTTP server in this process (it shares the frozen clock)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    uvicorn_server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", access_log=False, backlog=PARALLEL * 2)
    )
    thread = threading.Thread(target=uvicorn_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not uvicorn_server.started:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/api/v1"
    uvicorn_server.should_exit = True
    thread.join(timeout=15)
    sock.close()


def post(url: str, headers: dict[str, str], body: dict[str, Any] | None = None) -> Reply:
    request = urllib.request.Request(  # noqa: S310 (a local test server)
        url,
        data=json.dumps(body or {}).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def all_at_once(tasks: list[Callable[[], Reply]]) -> list[Reply]:
    """Run the tasks on their own threads, released together."""
    barrier = threading.Barrier(len(tasks))

    def run(task: Callable[[], Reply]) -> Reply:
        barrier.wait()
        return task()

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        return list(pool.map(run, tasks))


def drivers(settings: Settings, session_factory: sessionmaker[Session], count: int) -> list[Any]:
    """Separate accounts, so the per-user booking rate limit does not interfere."""
    return [bearer(settings, create_user(session_factory)) for _ in range(count)]


def booking_task(
    base: str, headers: dict[str, str], listing_id: uuid.UUID, start: datetime, end: datetime
) -> Callable[[], Reply]:
    body = booking_body(listing_id, start, end)
    key = {"Idempotency-Key": uuid.uuid4().hex}
    return lambda: post(f"{base}/bookings", {**headers, **key}, body)


def holding(session_factory: sessionmaker[Session], listing_id: uuid.UUID) -> list[Booking]:
    with session_factory() as session:
        return list(
            session.execute(
                select(Booking)
                .where(Booking.spot_id == listing_id, Booking.status.in_(HOLDING_STATUSES))
                .order_by(Booking.slot_index)
            ).scalars()
        )


def outcome(replies: list[Reply]) -> Counter[str]:
    return Counter(
        "created" if status == 201 else f"{status} {body['error']['code']}"
        for status, body in replies
    )


@pytest.mark.parametrize("capacity", [1, 3])
def test_parallel_bookings_fill_exactly_the_capacity_AVAIL_R3_BOOK_R5(
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
    capacity: int,
) -> None:
    spot = insert_listing(
        session_factory, insert_host(session_factory), 19.06, 72.83, capacity=capacity
    )
    start, end = window(frozen_clock)
    tasks = [
        booking_task(server, headers, spot, start, end)
        for headers in drivers(settings, session_factory, PARALLEL)
    ]
    began = time.monotonic()
    replies = all_at_once(tasks)
    elapsed = time.monotonic() - began

    assert outcome(replies) == {
        "created": capacity,
        "409 NO_AVAILABILITY": PARALLEL - capacity,
    }
    winners = sorted(body["slot_index"] for status, body in replies if status == 201)
    assert winners == list(range(1, capacity + 1))  # different spaces
    rows = holding(session_factory, spot)
    assert [row.slot_index for row in rows] == winners
    with session_factory() as session:
        conflicts = session.scalar(select(func.count()).select_from(AnalyticsEvent))
    assert conflicts == PARALLEL - capacity
    print(
        f"\n{PARALLEL} parallel bookings, capacity {capacity}: {capacity} created, "
        f"{PARALLEL - capacity} refused, {elapsed:.2f} s"
    )


def test_bookings_racing_the_expiry_job_never_double_book_AVAIL_R4(
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    """A lapsed hold is still in the table: 50 drivers book its space while the worker
    expires holds at the same moment. Exactly one new booking may take the space."""
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    start, end = window(frozen_clock)
    stale = insert_booking(
        session_factory,
        spot,
        create_user(session_factory),
        start,
        end,
        status="PENDING",
        reserved_until=frozen_clock - timedelta(seconds=1),
    )

    def expire() -> Reply:
        with session_factory() as session:
            expired = booking_service.expire_holds(session)
            session.commit()
        return 200, {"expired": expired}

    tasks = [
        booking_task(server, headers, spot, start, end)
        for headers in drivers(settings, session_factory, 50)
    ]
    replies = all_at_once([*tasks[:25], expire, expire, *tasks[25:]])

    bookings = [reply for reply in replies if "expired" not in reply[1]]
    assert outcome(bookings) == {"created": 1, "409 NO_AVAILABILITY": 49}
    assert sum(body["expired"] for _, body in replies if "expired" in body) <= 1
    rows = holding(session_factory, spot)
    assert len(rows) == 1
    assert rows[0].id != stale
    with session_factory() as session:
        old = session.get(Booking, stale)
        assert old is not None
        assert old.status == "EXPIRED"


def test_bookings_racing_a_cancellation_never_double_book_BOOK_F6(
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    """The only space is held; its driver cancels while 50 others try to book it. At most
    one of them gets it (the ones that ran before the cancel committed are refused)."""
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83)
    start, end = window(frozen_clock)
    holder = drivers(settings, session_factory, 1)[0]
    created = booking_task(server, holder, spot, start, end)()
    assert created[0] == 201, created
    cancel_url = f"{server}/bookings/{created[1]['id']}/cancel"

    tasks = [
        booking_task(server, headers, spot, start, end)
        for headers in drivers(settings, session_factory, 50)
    ]
    replies = all_at_once([*tasks[:25], lambda: post(cancel_url, holder), *tasks[25:]])

    cancel = replies[25]
    assert cancel[0] == 200, cancel
    assert cancel[1]["status"] == "CANCELLED"
    bookings = replies[:25] + replies[26:]
    results = outcome(bookings)
    assert set(results) <= {"created", "409 NO_AVAILABILITY"}
    assert results["created"] <= 1
    rows = holding(session_factory, spot)
    assert len(rows) == results["created"]
    if not rows:  # every racer was refused before the cancel landed: the space is free now
        late = booking_task(server, drivers(settings, session_factory, 1)[0], spot, start, end)()
        assert late[0] == 201
    assert len(holding(session_factory, spot)) == 1


def test_parallel_retries_with_one_key_make_one_booking(
    server: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    """A client retrying the same request on several connections at once (spec 13)."""
    spot = insert_listing(session_factory, insert_host(session_factory), 19.06, 72.83, capacity=5)
    headers = {**drivers(settings, session_factory, 1)[0], "Idempotency-Key": "same-request-1"}
    body = booking_body(spot, *window(frozen_clock))
    replies = all_at_once([lambda: post(f"{server}/bookings", headers, body)] * 10)
    assert [status for status, _ in replies] == [201] * 10
    assert len({json.dumps(body, sort_keys=True) for _, body in replies}) == 1
    assert len(holding(session_factory, spot)) == 1
