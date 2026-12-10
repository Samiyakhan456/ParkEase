"""Scanning QR passes (spec 12.2: QR-F2..F9, ACCESS-F1..F8, ACCESS-R1..R3) against real
PostgreSQL: entry and exit, every refusal reason, replayed screenshots, repeated request ids,
parallel scans, other parkings' passes, and the log row every attempt leaves."""

import json
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.main import create_app
from app.modules.access import service as access_service
from app.modules.access import tokens
from app.modules.access.gate_controller import GateStatus
from app.modules.access.models import EntryLog, QrCredential
from app.modules.access.schemas import IDENTITY_NOTICE
from app.modules.booking.models import Booking, BookingStatusHistory
from tests.conftest import UNREACHABLE_REDIS_URL, make_settings
from tests.factories import (
    bearer,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    qr_token,
    scan,
    scanner_key,
)

LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    host_id = insert_host(session_factory)
    return insert_listing(session_factory, host_id, LAT, LNG, title="Bandra basement")


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


@pytest.fixture
def key(session_factory: sessionmaker[Session], spot: uuid.UUID) -> str:
    return scanner_key(session_factory, spot)


@pytest.fixture
def times(frozen_clock: datetime) -> tuple[datetime, datetime]:
    """A two-hour booking that starts an hour after the frozen time."""
    start = frozen_clock + timedelta(hours=1)
    return start, start + timedelta(hours=2)


def booked(
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
    **options: Any,
) -> uuid.UUID:
    return insert_booking(session_factory, spot, driver_id, *times, **options)


def booking_row(session_factory: sessionmaker[Session], booking_id: uuid.UUID) -> Booking:
    with session_factory() as session:
        row = session.get(Booking, booking_id)
        assert row is not None
        return row


def logs(session_factory: sessionmaker[Session]) -> list[EntryLog]:
    with session_factory() as session:
        return list(session.scalars(select(EntryLog).order_by(EntryLog.id)))


def topics(session_factory: sessionmaker[Session]) -> list[str]:
    with session_factory() as session:
        return list(session.scalars(select(OutboxEvent.topic).order_by(OutboxEvent.id)))


# ---------- the happy path ----------


def test_entry_then_exit_QR_F5_F6_ACCESS_F1_F2_F5_F6_F7(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)

    clock.freeze(start - timedelta(minutes=15))  # the first moment entry is allowed
    entered = scan(client, key, token, "ENTRY")
    assert entered["access_granted"] is True
    assert entered["action"] == "ENTRY"
    assert entered["message"] == "Entry granted."
    assert entered["notice"] == IDENTITY_NOTICE
    assert entered["duplicate"] is False
    assert entered["booking"]["id"] == str(booking_id)
    assert entered["booking"]["reference"] == "PE-" + str(booking_id)[:8].upper()
    assert entered["booking"]["spot_title"] == "Bandra basement"
    assert entered["booking"]["vehicle_type"] == "CAR"
    assert entered["late"] is None
    row = booking_row(session_factory, booking_id)
    assert (row.status, row.checked_in_at) == ("CHECKED_IN", start - timedelta(minutes=15))

    clock.freeze(end + timedelta(minutes=10))  # inside the grace period
    left = scan(client, key, token, "EXIT")
    assert left["access_granted"] is True
    assert left["message"] == "Exit granted."
    assert left["late"]["fee_paise"] == 0
    assert Decimal(left["late"]["minutes"]) == 0
    row = booking_row(session_factory, booking_id)
    assert (row.status, row.checked_out_at, row.late_fee_paise) == (
        "COMPLETED",
        end + timedelta(minutes=10),
        0,
    )

    entry, exit_ = logs(session_factory)
    for log_row, action, at in (
        (entry, "ENTRY", start - timedelta(minutes=15)),
        (exit_, "EXIT", end + timedelta(minutes=10)),
    ):
        assert (log_row.action, log_row.success, log_row.reason_if_failed) == (action, True, None)
        assert log_row.booking_id == booking_id
        assert log_row.spot_id == spot
        assert log_row.gate_id is not None and log_row.scanner_id is not None  # ACCESS-F7
        assert log_row.scanned_at == at  # server time (ACCESS-R2)
        assert log_row.actor_user_id is None
    with session_factory() as session:
        history = session.execute(
            select(BookingStatusHistory.from_status, BookingStatusHistory.to_status)
            .where(BookingStatusHistory.booking_id == booking_id)
            .order_by(BookingStatusHistory.id)
        ).all()
        actors = set(
            session.scalars(
                select(BookingStatusHistory.actor).where(
                    BookingStatusHistory.booking_id == booking_id
                )
            )
        )
    assert [tuple(step) for step in history] == [
        ("CONFIRMED", "CHECKED_IN"),
        ("CHECKED_IN", "COMPLETED"),
    ]
    assert actors == {"scanner"}
    assert {"booking.checked_in", "booking.completed"} <= set(topics(session_factory))


@pytest.mark.parametrize(
    ("after_end", "minutes", "fee"),
    [
        (timedelta(minutes=25), "15.00", 5000),
        (timedelta(minutes=25, seconds=1), "15.02", 10000),
        (timedelta(hours=3), "170.00", 60000),
    ],
    ids=["25m", "25m01s", "3h"],
)
def test_a_late_exit_records_the_overstay_fee_PEN_F1_F2_F3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
    after_end: timedelta,
    minutes: str,
    fee: int,
) -> None:
    start, end = times
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"]
    clock.freeze(end + after_end)
    left = scan(client, key, token, "EXIT")
    assert left["access_granted"] is True
    assert (Decimal(left["late"]["minutes"]), left["late"]["fee_paise"]) == (Decimal(minutes), fee)
    row = booking_row(session_factory, booking_id)
    assert (row.late_minutes, row.late_fee_paise) == (Decimal(minutes), fee)
    with session_factory() as session:
        completed = session.scalars(
            select(OutboxEvent.payload).where(OutboxEvent.topic == "booking.completed")
        ).one()
    assert completed["late_fee_paise"] == fee  # for penalty collection (Gate 7)
    assert completed["penalty_host_share_bps"] == 8000


# ---------- refusals ----------


@pytest.mark.parametrize(
    "moment",
    [
        lambda start, end: start - timedelta(minutes=15, seconds=1),
        lambda start, end: end + timedelta(seconds=1),
    ],
    ids=["before-the-window", "after-the-end"],
)
def test_entry_only_inside_the_access_window_QR_R2(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
    moment: Callable[[datetime, datetime], datetime],
) -> None:
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(moment(*times))
    refused = scan(client, key, token, "ENTRY")
    assert (refused["access_granted"], refused["reason"]) == (False, "INVALID_ACCESS_WINDOW")
    assert refused["booking"]["id"] == str(booking_id)  # the guard can see whose it is
    assert booking_row(session_factory, booking_id).status == "CONFIRMED"


def test_an_expired_pass_is_refused_QR_R5(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"]
    clock.freeze(end + timedelta(hours=24, seconds=1))  # valid_until = end + 24 h
    refused = scan(client, key, token, "EXIT")
    assert (refused["access_granted"], refused["reason"]) == (False, "EXPIRED_QR")
    assert refused["message"] == "This pass has expired."
    assert booking_row(session_factory, booking_id).status == "CHECKED_IN"  # a host override


class RecordingGate:
    """A barrier controller that remembers which gates it was asked to open."""

    def __init__(self) -> None:
        self.opened: list[uuid.UUID] = []

    def open(self, gate_id: uuid.UUID) -> None:
        self.opened.append(gate_id)

    def status(self, gate_id: uuid.UUID) -> GateStatus:
        return "unknown"


class BrokenGate(RecordingGate):
    def open(self, gate_id: uuid.UUID) -> None:
        raise RuntimeError("the barrier is offline")


def test_a_fresh_grant_opens_the_gate_and_nothing_else_does(
    app: FastAPI,
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    """Spec 8.8: the GateController is called after a granted scan has committed; a repeated
    request and a refusal do not open the barrier again."""
    gate = RecordingGate()
    app.state.gate_controller = gate
    gate_id = uuid.UUID(
        client.get("/api/v1/access/device", headers={"X-Scanner-Key": key}).json()["gate_id"]
    )
    start, end = times
    token = qr_token(client, driver, booked(session_factory, spot, driver_id, times))
    clock.freeze(start)
    request_id = uuid.uuid4()
    assert scan(client, key, token, "ENTRY", request_id)["access_granted"]
    assert scan(client, key, token, "ENTRY", request_id)["duplicate"]
    assert not scan(client, key, token, "ENTRY")["access_granted"]
    assert gate.opened == [gate_id]
    clock.freeze(end)
    assert scan(client, key, token, "EXIT")["access_granted"]
    assert gate.opened == [gate_id, gate_id]


def test_a_barrier_that_fails_does_not_undo_the_decision(
    app: FastAPI,
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    app.state.gate_controller = BrokenGate()
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    assert scan(client, key, token, "ENTRY")["access_granted"]
    assert booking_row(session_factory, booking_id).status == "CHECKED_IN"


def bad_tokens(good: str) -> dict[str, str]:
    encoded, signature = good.split(".")
    payload = json.loads(tokens._decode(encoded))
    longer = tokens._encode(json.dumps({**payload, "vu": payload["vu"] + 86_400}).encode())
    forged_claims = tokens.Claims(
        booking_id=uuid.UUID(payload["bid"]),
        token_id=uuid.UUID(payload["tid"]),
        valid_from=payload["vf"],
        valid_until=payload["vu"],
        kid=payload["kid"],
    )
    return {
        "garbage": "not-a-pass",
        "no-signature": encoded,
        "extended": f"{longer}.{signature}",
        "forged": tokens.sign(forged_claims, "a-secret-this-server-never-had-" * 2),
        "other-signature": f"{encoded}.{'A' * len(signature)}",
    }


@pytest.mark.parametrize(
    "kind", ["garbage", "no-signature", "extended", "forged", "other-signature"]
)
def test_bad_tokens_are_refused_and_logged_without_a_booking_QR_R4_ACCESS_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
    kind: str,
) -> None:
    booking_id = booked(session_factory, spot, driver_id, times)
    token = bad_tokens(qr_token(client, driver, booking_id))[kind]
    clock.freeze(times[0])
    refused = scan(client, key, token, "ENTRY")
    assert refused == {
        "access_granted": False,
        "action": "ENTRY",
        "reason": "INVALID_SIGNATURE",
        "message": "This is not a valid ParkEase pass.",
        "booking": None,
        "late": None,
        "duplicate": False,
        "notice": IDENTITY_NOTICE,
    }
    [row] = logs(session_factory)
    assert (row.success, row.reason_if_failed, row.booking_id, row.token_id) == (
        False,
        "INVALID_SIGNATURE",
        None,
        None,
    )
    assert row.spot_id == spot
    assert booking_row(session_factory, booking_id).status == "CONFIRMED"
    with session_factory() as session:
        denied = session.scalars(
            select(OutboxEvent.payload).where(OutboxEvent.topic == "access.denied")
        ).one()
    assert denied["reason"] == "INVALID_SIGNATURE"  # for the Risk rules (Gate 8)
    assert token not in json.dumps(denied)


def test_replayed_screenshots_are_refused_by_state_QR_R6_QR_R8(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["access_granted"]
    again = scan(client, key, token, "ENTRY")  # a screenshot handed to a second car
    assert (again["access_granted"], again["reason"]) == (False, "ALREADY_CHECKED_IN")
    assert again["booking"]["id"] == str(booking_id)
    clock.freeze(end)
    assert scan(client, key, token, "EXIT")["access_granted"]
    exit_again = scan(client, key, token, "EXIT")
    entry_again = scan(client, key, token, "ENTRY")
    # The spec's codes, with words that tell the guard the car has already left.
    assert (exit_again["reason"], entry_again["reason"]) == (
        "NOT_CHECKED_IN",
        "BOOKING_NOT_CONFIRMED",
    )
    assert exit_again["message"] == entry_again["message"] == access_service.ALREADY_LEFT
    rows = logs(session_factory)
    assert [(row.action, row.success, row.reason_if_failed) for row in rows] == [
        ("ENTRY", True, None),
        ("ENTRY", False, "ALREADY_CHECKED_IN"),
        ("EXIT", True, None),
        ("EXIT", False, "NOT_CHECKED_IN"),
        ("ENTRY", False, "BOOKING_NOT_CONFIRMED"),
    ]


@pytest.mark.parametrize("status", ["PENDING", "FAILED", "EXPIRED"])
def test_a_booking_that_was_never_confirmed_cannot_exit_QR_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
    status: str,
) -> None:
    """A credential only exists for a confirmed booking; if the booking's status changes
    under it (straight in the table here), scans follow the booking, not the credential."""
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    with session_factory() as session:
        session.execute(
            text("UPDATE bookings SET status = :status WHERE id = :id"),
            {"status": status, "id": booking_id},
        )
        session.commit()
    clock.freeze(times[0])
    assert scan(client, key, token, "ENTRY")["reason"] == "BOOKING_NOT_CONFIRMED"
    assert scan(client, key, token, "EXIT")["reason"] == "BOOKING_NOT_CONFIRMED"


def test_a_pass_from_another_parking_reads_as_not_found_ACCESS_R3(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    elsewhere = insert_listing(session_factory, insert_host(session_factory), LAT, LNG)
    other_key = scanner_key(session_factory, elsewhere)
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    refused = scan(client, other_key, token, "ENTRY")
    assert (refused["access_granted"], refused["reason"], refused["booking"]) == (
        False,
        "BOOKING_NOT_FOUND",
        None,
    )
    # Revoked or not, the other parking learns nothing more (DECISIONS D55).
    with session_factory() as session:
        session.execute(
            text(
                "UPDATE qr_credentials SET status = 'REVOKED', revoked_at = now(), "
                "revoke_reason = 'test' WHERE booking_id = :id"
            ),
            {"id": booking_id},
        )
        session.commit()
    assert scan(client, other_key, token, "ENTRY")["reason"] == "BOOKING_NOT_FOUND"
    rows = logs(session_factory)
    assert [(row.spot_id, row.booking_id) for row in rows] == [(elsewhere, None)] * 2
    assert booking_row(session_factory, booking_id).status == "CONFIRMED"


def test_a_signed_pass_whose_credential_does_not_exist_is_not_found(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    """A token signed with our key but naming no credential (a leaked key would allow this,
    and so would a credential id paired with another booking's id)."""
    start, end = times
    claims = tokens.Claims(
        booking_id=uuid.uuid4(),
        token_id=uuid.uuid4(),
        valid_from=int(start.timestamp()),
        valid_until=int(end.timestamp()),
        kid=settings.qr_active_kid,
    )
    token = tokens.sign(claims, settings.qr_secret_map[settings.qr_active_kid])
    clock.freeze(start)
    assert scan(client, key, token, "ENTRY")["reason"] == "BOOKING_NOT_FOUND"


# ---------- repeated request ids and parallel scans (QR-R8) ----------


def test_a_repeated_request_id_gets_the_first_answer_QR_R8(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    request_id = uuid.uuid4()
    first = scan(client, key, token, "ENTRY", request_id)
    assert first["access_granted"] is True
    for _ in range(2):  # the scanner retried after a timeout
        retried = scan(client, key, token, "ENTRY", request_id)
        assert retried == {**first, "duplicate": True}
    # Even with another token or action, the request id decides (spec 12.2 step 1).
    assert scan(client, key, "junk", "EXIT", request_id) == {**first, "duplicate": True}

    refused_id = uuid.uuid4()
    refused = scan(client, key, "junk", "ENTRY", refused_id)
    assert scan(client, key, "junk", "ENTRY", refused_id) == {**refused, "duplicate": True}

    rows = logs(session_factory)
    assert [(row.action, row.success, row.reason_if_failed) for row in rows] == [
        ("ENTRY", True, None),
        ("ENTRY", False, "DUPLICATE_REQUEST"),
        ("ENTRY", False, "DUPLICATE_REQUEST"),
        ("ENTRY", False, "DUPLICATE_REQUEST"),
        ("ENTRY", False, "INVALID_SIGNATURE"),
        ("ENTRY", False, "DUPLICATE_REQUEST"),
    ]
    assert {row.request_id for row in rows[:4]} == {str(request_id)}
    with session_factory() as session:
        transitions = session.scalar(
            select(text("count(*)"))
            .select_from(BookingStatusHistory)
            .where(BookingStatusHistory.booking_id == booking_id)
        )
    assert transitions == 1  # one CHECKED_IN, however many retries


def test_the_same_request_id_on_another_scanner_is_another_scan(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    second_key = scanner_key(session_factory, spot, gate="Back gate")
    token = qr_token(client, driver, booked(session_factory, spot, driver_id, times))
    clock.freeze(times[0])
    request_id = uuid.uuid4()
    assert scan(client, key, token, "ENTRY", request_id)["access_granted"]
    other = scan(client, second_key, token, "ENTRY", request_id)
    assert (other["duplicate"], other["reason"]) == (False, "ALREADY_CHECKED_IN")


Reply = tuple[int, dict[str, Any]]


def post_scan(base: str, key: str, body: dict[str, Any]) -> Reply:
    request = urllib.request.Request(  # noqa: S310 (a local test server)
        f"{base}/access/scan",
        data=json.dumps(body).encode(),
        headers={"X-Scanner-Key": key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def all_at_once(tasks: list[Callable[[], Reply]]) -> list[Reply]:
    barrier = threading.Barrier(len(tasks))

    def run(task: Callable[[], Reply]) -> Reply:
        barrier.wait()
        return task()

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        return list(pool.map(run, tasks))


def test_parallel_scans_let_a_booking_through_once_QR_R8(
    server: str,
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    """Twenty guards scan the same pass at the same moment, at two gates: one entry. Then
    ten retries of one exit request: one exit, nine copies of its answer."""
    keys = [scanner_key(session_factory, spot), scanner_key(session_factory, spot, "Back gate")]
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])

    def entry(index: int) -> Callable[[], Reply]:
        body = {"token": token, "action": "ENTRY", "request_id": str(uuid.uuid4())}
        return lambda: post_scan(server, keys[index % 2], body)

    replies = all_at_once([entry(index) for index in range(20)])
    assert {status for status, _ in replies} == {200}
    decisions = sorted(str(reply["reason"]) for _, reply in replies)
    assert decisions == ["ALREADY_CHECKED_IN"] * 19 + ["None"]

    clock.freeze(times[1])
    body = {"token": token, "action": "EXIT", "request_id": str(uuid.uuid4())}
    replies = all_at_once([lambda: post_scan(server, keys[0], body)] * 10)
    assert sorted(reply["duplicate"] for _, reply in replies) == [False] + [True] * 9
    assert all(reply["access_granted"] for _, reply in replies)

    rows = logs(session_factory)
    successes = [(row.action, row.success) for row in rows if row.success]
    assert successes == [("ENTRY", True), ("EXIT", True)]
    assert len(rows) == 30
    assert booking_row(session_factory, booking_id).status == "COMPLETED"


# ---------- the log itself ----------


def test_entry_logs_cannot_be_changed_or_deleted_ACCESS_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    key: str,
    frozen_clock: datetime,
) -> None:
    scan(client, key, "junk", "ENTRY")
    for statement in (
        "UPDATE entry_logs SET success = true, reason_if_failed = NULL",
        "DELETE FROM entry_logs",
    ):
        with session_factory() as session, pytest.raises(DBAPIError, match="append-only"):
            session.execute(text(statement))
    assert len(logs(session_factory)) == 1


def test_one_successful_entry_per_booking_even_written_directly_QR_R8(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
) -> None:
    """The partial unique index is the last line behind the row lock."""
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    assert scan(client, key, token, "ENTRY")["access_granted"]
    with session_factory() as session, pytest.raises(DBAPIError, match="one_success_per_action"):
        session.execute(
            text(
                "INSERT INTO entry_logs (booking_id, spot_id, action, success, request_id) "
                "VALUES (:booking, :spot, 'ENTRY', true, 'by-hand')"
            ),
            {"booking": booking_id, "spot": spot},
        )


# ---------- without Redis, and what is never logged ----------


def test_scans_work_with_redis_down(
    session_factory: sessionmaker[Session],
    settings: Settings,
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    key: str,
    times: tuple[datetime, datetime],
    tmp_path: Path,
) -> None:
    app = create_app(
        make_settings(
            database_url=settings.database_url,
            redis_url=UNREACHABLE_REDIS_URL,
            storage_dir=tmp_path / "uploads",
            private_storage_dir=tmp_path / "private",
        )
    )
    booking_id = booked(session_factory, spot, driver_id, times)
    with TestClient(app) as client:
        token = qr_token(client, bearer(settings, driver_id), booking_id)
        clock.freeze(times[0])
        assert scan(client, key, token, "ENTRY")["access_granted"]


def test_no_pass_token_or_scanner_key_is_logged_QR_F9(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    key: str,
    times: tuple[datetime, datetime],
    capsys: pytest.CaptureFixture[str],
) -> None:
    booking_id = booked(session_factory, spot, driver_id, times)
    token = qr_token(client, driver, booking_id)
    clock.freeze(times[0])
    scan(client, key, token, "ENTRY")
    scan(client, key, token, "ENTRY")
    scan(client, key, token + "x", "EXIT")
    client.post("/api/v1/access/scan", headers={"X-Scanner-Key": key + "x"}, json={})
    output = capsys.readouterr().out
    assert '"event": "access.scan"' in output
    for secret in (token, key, token.split(".")[1]):
        assert secret not in output
    with session_factory() as session:
        stored = json.dumps([row.response for row in session.scalars(select(EntryLog))])
        credential = session.scalars(select(QrCredential)).one()
    assert token not in stored and key not in stored
    assert credential.booking_id == booking_id  # the credential row holds no token
    metrics = client.get("/metrics").text
    assert 'parkease_access_scans_total{action="ENTRY",result="granted"}' in metrics
    assert 'parkease_access_scans_total{action="ENTRY",result="ALREADY_CHECKED_IN"}' in metrics
