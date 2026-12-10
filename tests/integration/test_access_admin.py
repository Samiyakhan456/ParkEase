"""Gates, scanner devices, manual overrides and access logs (spec 8.9, 12.3, 12.4: QR-R7,
ACCESS-F9, ACCESS-R1) against real PostgreSQL, and the `create-scanner` operator command."""

import hashlib
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings, get_settings
from app.main import create_app
from app.modules.access import cli
from app.modules.access.models import EntryLog, Gate, ScannerDevice
from app.modules.booking.models import Booking, BookingStatusHistory
from tests.conftest import make_settings
from tests.factories import (
    bearer,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    owner_headers,
    qr_token,
    scan,
    scanner_key,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, title="Mine")


@pytest.fixture
def host(
    settings: Settings, session_factory: sessionmaker[Session], spot: uuid.UUID
) -> dict[str, str]:
    return owner_headers(settings, session_factory, spot)


@pytest.fixture
def other_spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG, title="Theirs")


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def times(frozen_clock: datetime) -> tuple[datetime, datetime]:
    start = frozen_clock + timedelta(hours=1)
    return start, start + timedelta(hours=2)


def audits(session_factory: sessionmaker[Session], action: str) -> list[AuditLog]:
    with session_factory() as session:
        return list(
            session.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        )


def booking_row(session_factory: sessionmaker[Session], booking_id: uuid.UUID) -> Booking:
    with session_factory() as session:
        row = session.get(Booking, booking_id)
        assert row is not None
        return row


# ---------- gates and devices (spec 12.4) ----------


def test_a_verified_host_adds_gates_and_scanner_devices(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    other_spot: uuid.UUID,
    host: dict[str, str],
    frozen_clock: datetime,
) -> None:
    created = client.post(
        f"{API}/hosts/me/gates", headers=host, json={"listing_id": str(spot), "name": "Main gate"}
    )
    assert created.status_code == 201, created.text
    gate = created.json()
    assert (gate["listing_id"], gate["listing_title"], gate["name"], gate["devices"]) == (
        str(spot),
        "Mine",
        "Main gate",
        [],
    )
    device = client.post(
        f"{API}/hosts/me/gates/{gate['id']}/devices", headers=host, json={"name": "Guard phone"}
    )
    assert device.status_code == 201, device.text
    key = device.json()["api_key"]
    assert key.startswith("pek_") and len(key) > 40
    with session_factory() as session:
        stored = session.get(ScannerDevice, uuid.UUID(device.json()["id"]))
        assert stored is not None
        assert stored.api_key_hash == hashlib.sha256(key.encode()).hexdigest()  # never the key

    listed = client.get(f"{API}/hosts/me/gates", headers=host)
    assert listed.status_code == 200
    [only] = listed.json()
    assert [d["name"] for d in only["devices"]] == ["Guard phone"]
    assert "api_key" not in only["devices"][0]  # shown once, at creation
    assert client.get(f"{API}/hosts/me/gates?listing_id={other_spot}", headers=host).json() == []

    who = client.get(f"{API}/access/device", headers={"X-Scanner-Key": key})
    assert who.status_code == 200, who.text
    assert who.json() == {
        "device_id": device.json()["id"],
        "device_name": "Guard phone",
        "gate_id": gate["id"],
        "gate_name": "Main gate",
        "listing_id": str(spot),
        "listing_title": "Mine",
    }
    revoked = client.post(f"{API}/hosts/me/devices/{device.json()['id']}/revoke", headers=host)
    assert revoked.status_code == 200
    assert (revoked.json()["is_active"], revoked.json()["revoked_at"]) == (
        False,
        frozen_clock.isoformat().replace("+00:00", "Z"),
    )
    refused = client.get(f"{API}/access/device", headers={"X-Scanner-Key": key})
    assert (refused.status_code, refused.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
    assert [a.action for a in audits(session_factory, "gate.create")] == ["gate.create"]
    assert len(audits(session_factory, "scanner_device.create")) == 1
    assert len(audits(session_factory, "scanner_device.revoke")) == 1
    for row in audits(session_factory, "scanner_device.create"):
        assert key not in str(row.after)


def test_hosts_manage_only_their_own_gates(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    other_spot: uuid.UUID,
    host: dict[str, str],
    driver_id: uuid.UUID,
) -> None:
    theirs = client.post(
        f"{API}/hosts/me/gates", headers=host, json={"listing_id": str(other_spot), "name": "G"}
    )
    assert theirs.status_code == 404
    other_host = owner_headers(settings, session_factory, other_spot)
    gate = client.post(
        f"{API}/hosts/me/gates",
        headers=other_host,
        json={"listing_id": str(other_spot), "name": "G"},
    ).json()
    device = client.post(
        f"{API}/hosts/me/gates/{gate['id']}/devices", headers=other_host, json={"name": "D"}
    ).json()
    assert (
        client.post(f"{API}/hosts/me/gates/{gate['id']}/devices", headers=host, json={"name": "D"})
    ).status_code == 404
    assert client.post(
        f"{API}/hosts/me/devices/{device['id']}/revoke", headers=host
    ).status_code == (404)
    assert client.get(f"{API}/hosts/me/gates", headers=host).json() == []
    driver = bearer(settings, driver_id)
    assert client.get(f"{API}/hosts/me/gates", headers=driver).status_code == 403
    assert (
        client.post(
            f"{API}/hosts/me/gates", headers=host, json={"listing_id": str(spot), "name": ""}
        ).status_code
        == 422
    )


def test_an_unverified_host_cannot_add_gates(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    pending = insert_listing(
        session_factory,
        insert_host(session_factory, status="UNDER_REVIEW"),
        LAT,
        LNG,
        verification_status="PENDING",
        is_active=False,
    )
    refused = client.post(
        f"{API}/hosts/me/gates",
        headers=owner_headers(settings, session_factory, pending),
        json={"listing_id": str(pending), "name": "Main gate"},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "HOST_NOT_VERIFIED")


def test_scans_need_a_valid_scanner_key(
    client: TestClient, session_factory: sessionmaker[Session], spot: uuid.UUID
) -> None:
    body = {"token": "x", "action": "ENTRY", "request_id": str(uuid.uuid4())}
    key = scanner_key(session_factory, spot)
    for headers in (
        {},
        {"X-Scanner-Key": "pek_wrong"},
        {"X-Scanner-Key": key[:-1]},
        {"X-Scanner-Key": "x" * 500},
    ):
        refused = client.post(f"{API}/access/scan", headers=headers, json=body)
        assert (refused.status_code, refused.json()["error"]["code"]) == (401, "UNAUTHENTICATED")
    with session_factory() as session:
        gate = session.scalars(select(Gate)).one()
        gate.is_active = False  # a switched-off gate's devices stop too
        session.commit()
    assert (
        client.post(f"{API}/access/scan", headers={"X-Scanner-Key": key}, json=body).status_code
        == 401
    )
    with session_factory() as session:
        assert session.scalars(select(EntryLog)).all() == []  # no device, nothing to log


def test_scans_are_rate_limited_per_device(
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    tmp_path: Path,
    frozen_clock: datetime,
) -> None:
    app = create_app(
        make_settings(
            database_url=settings.database_url,
            storage_dir=tmp_path / "uploads",
            private_storage_dir=tmp_path / "private",
            scans_per_device_per_minute=2,
        )
    )
    first, second = scanner_key(session_factory, spot), scanner_key(session_factory, spot)
    with TestClient(app) as client:
        scan(client, first, "junk")
        scan(client, first, "junk")
        limited = client.post(
            f"{API}/access/scan",
            headers={"X-Scanner-Key": first},
            json={"token": "junk", "action": "ENTRY", "request_id": str(uuid.uuid4())},
        )
        assert (limited.status_code, limited.json()["error"]["code"]) == (429, "RATE_LIMITED")
        assert scan(client, second, "junk")["reason"] == "INVALID_SIGNATURE"  # its own budget


# ---------- manual override (QR-R7, ACCESS-F9, spec 12.3) ----------


def override(
    client: TestClient, headers: dict[str, str], booking_id: uuid.UUID, action: str, **extra: str
) -> dict[str, Any]:
    response = client.post(
        f"{API}/access/override",
        headers=headers,
        json={
            "booking_id": str(booking_id),
            "action": action,
            "reason": extra.pop("reason", "Phone battery died"),
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_host_lets_a_driver_in_and_out_by_hand_QR_R7_ACCESS_F9(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = insert_booking(session_factory, spot, driver_id, start, end)
    host_user = owner_headers(settings, session_factory, spot)
    scanner_key(session_factory, spot)  # the listing's gate
    with session_factory() as session:
        gate_id = session.scalars(select(Gate.id)).one()

    # Early, before the entry window: an override is not bound by it.
    entered = override(client, host_user, booking_id, "OVERRIDE_ENTRY", gate_id=str(gate_id))
    assert (entered["access_granted"], entered["action"], entered["message"]) == (
        True,
        "OVERRIDE_ENTRY",
        "Entry granted by manual override.",
    )
    again = override(client, host_user, booking_id, "OVERRIDE_ENTRY")
    assert (again["access_granted"], again["reason"]) == (False, "ALREADY_CHECKED_IN")

    clock.freeze(end + timedelta(minutes=40))  # 30 minutes beyond the grace period
    host_user = owner_headers(settings, session_factory, spot)  # a token issued at the new time
    left = override(client, host_user, booking_id, "OVERRIDE_EXIT", reason="Scanner offline")
    assert left["access_granted"] is True
    assert (Decimal(left["late"]["minutes"]), left["late"]["fee_paise"]) == (Decimal(30), 10000)
    assert booking_row(session_factory, booking_id).status == "COMPLETED"

    with session_factory() as session:
        rows = session.scalars(select(EntryLog).order_by(EntryLog.id)).all()
        host_id = (
            session.execute(select(AuditLog.actor_id).where(AuditLog.action == "access.override"))
            .scalars()
            .first()
        )
    overrides = [row for row in rows if row.actor_user_id is not None]
    assert [(r.action, r.success, r.reason_if_failed, r.gate_id) for r in overrides] == [
        ("OVERRIDE_ENTRY", True, None, gate_id),
        ("OVERRIDE_ENTRY", False, "ALREADY_CHECKED_IN", None),
        ("OVERRIDE_EXIT", True, None, None),
    ]
    assert [r.override_reason for r in overrides] == [
        "Phone battery died",
        "Phone battery died",
        "Scanner offline",
    ]
    assert {r.actor_user_id for r in overrides} == {host_id}
    audited = audits(session_factory, "access.override")
    assert [(a.actor_role, a.before, a.after["status"], a.after["granted"]) for a in audited] == [
        ("HOST", {"status": "CONFIRMED"}, "CHECKED_IN", True),
        ("HOST", {"status": "CHECKED_IN"}, "CHECKED_IN", False),
        ("HOST", {"status": "CHECKED_IN"}, "COMPLETED", True),
    ]


def test_an_override_exit_without_an_entry_goes_through_check_in(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
) -> None:
    """The guard forgot to scan the car in. An admin lets it out: the booking's history
    still reads CONFIRMED -> CHECKED_IN -> COMPLETED (DECISIONS D57)."""
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    clock.freeze(times[1])
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    left = override(client, admin, booking_id, "OVERRIDE_EXIT", reason="Missed the entry scan")
    assert left["access_granted"] is True
    with session_factory() as session:
        history = session.execute(
            select(
                BookingStatusHistory.from_status,
                BookingStatusHistory.to_status,
                BookingStatusHistory.actor,
                BookingStatusHistory.reason,
            )
            .where(BookingStatusHistory.booking_id == booking_id)
            .order_by(BookingStatusHistory.id)
        ).all()
    assert [tuple(step) for step in history] == [
        ("CONFIRMED", "CHECKED_IN", "admin", "Missed the entry scan"),
        ("CHECKED_IN", "COMPLETED", "admin", "Missed the entry scan"),
    ]
    [audited] = audits(session_factory, "access.override")
    assert audited.actor_role == "ADMIN"


@pytest.mark.parametrize("status", ["PENDING", "CANCELLED", "COMPLETED"])
def test_an_override_follows_the_booking_state_QR_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    host: dict[str, str],
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
    status: str,
) -> None:
    booking_id = insert_booking(
        session_factory,
        spot,
        driver_id,
        *times,
        status=status,
        reserved_until=clock.now() + timedelta(minutes=10) if status == "PENDING" else None,
    )
    entry = override(client, host, booking_id, "OVERRIDE_ENTRY")
    assert (entry["access_granted"], entry["reason"]) == (False, "BOOKING_NOT_CONFIRMED")
    exit_ = override(client, host, booking_id, "OVERRIDE_EXIT")
    expected = "BOOKING_NOT_CONFIRMED" if status == "PENDING" else "NOT_CHECKED_IN"
    assert (exit_["access_granted"], exit_["reason"]) == (False, expected)
    assert booking_row(session_factory, booking_id).status == status


def test_only_the_listings_host_or_an_admin_can_override(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    other_spot: uuid.UUID,
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    body = {"booking_id": str(booking_id), "action": "OVERRIDE_ENTRY", "reason": "Let them in"}
    other_host = owner_headers(settings, session_factory, other_spot)
    driver = bearer(settings, driver_id)
    url = f"{API}/access/override"
    assert client.post(url, headers=other_host, json=body).status_code == 404
    assert client.post(url, headers=driver, json=body).status_code == 403
    assert client.post(url, headers={}, json=body).status_code == 401
    host = owner_headers(settings, session_factory, spot)
    for bad in ({**body, "reason": "no"}, {**body, "action": "ENTRY"}, {**body, "reason": ""}):
        assert client.post(url, headers=host, json=bad).status_code == 422
    with session_factory() as session:
        their_gate = Gate(id=uuid.uuid4(), spot_id=other_spot, name="G", created_at=clock.now())
        session.add(their_gate)
        session.commit()
        their_gate_id = their_gate.id
    wrong_gate = client.post(url, headers=host, json={**body, "gate_id": str(their_gate_id)})
    assert (wrong_gate.status_code, wrong_gate.json()["error"]["message"]) == (
        404,
        "Gate not found.",
    )
    assert booking_row(session_factory, booking_id).status == "CONFIRMED"


# ---------- access logs (spec 8.9) ----------


def test_hosts_see_their_own_access_logs_and_admins_see_all_ACCESS_R1(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    other_spot: uuid.UUID,
    driver_id: uuid.UUID,
    times: tuple[datetime, datetime],
) -> None:
    mine, theirs = scanner_key(session_factory, spot), scanner_key(session_factory, other_spot)
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, bearer(settings, driver_id), booking_id)
    clock.freeze(times[0])
    scan(client, mine, token, "ENTRY")
    scan(client, mine, token, "ENTRY")
    scan(client, mine, "junk", "EXIT")
    scan(client, theirs, token, "ENTRY")
    host = owner_headers(settings, session_factory, spot)

    page = client.get(f"{API}/hosts/me/access-logs", headers=host)
    assert page.status_code == 200, page.text
    body = page.json()
    assert (body["total"], body["limit"], body["offset"]) == (3, 50, 0)
    assert [(i["action"], i["success"], i["reason"]) for i in body["items"]] == [
        ("EXIT", False, "INVALID_SIGNATURE"),  # newest first
        ("ENTRY", False, "ALREADY_CHECKED_IN"),
        ("ENTRY", True, None),
    ]
    assert {i["listing_id"] for i in body["items"]} == {str(spot)}
    assert body["items"][0]["booking_id"] is None

    failed = client.get(f"{API}/hosts/me/access-logs?success=false&limit=1", headers=host).json()
    assert (failed["total"], len(failed["items"])) == (2, 1)
    entries = client.get(
        f"{API}/hosts/me/access-logs",
        headers=host,
        params={"action": "ENTRY", "booking_id": str(booking_id)},
    ).json()
    assert entries["total"] == 2
    later = client.get(
        f"{API}/hosts/me/access-logs",
        headers=host,
        params={"since": (times[0] + timedelta(seconds=1)).isoformat()},
    ).json()
    assert later["total"] == 0

    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    everything = client.get(f"{API}/admin/access-logs", headers=admin).json()
    assert everything["total"] == 4
    their_row = everything["items"][0]
    assert (their_row["listing_id"], their_row["reason"], their_row["booking_id"]) == (
        str(other_spot),
        "BOOKING_NOT_FOUND",
        None,
    )
    assert client.get(f"{API}/admin/access-logs", headers=host).status_code == 403
    driver = bearer(settings, driver_id)
    assert client.get(f"{API}/hosts/me/access-logs", headers=driver).status_code == 403
    bad = client.get(f"{API}/hosts/me/access-logs?since=2026-12-10T10:00:00", headers=host)
    assert bad.status_code == 422  # times need an offset


# ---------- the operator command ----------


def test_create_scanner_prints_the_key_once(
    session_factory: sessionmaker[Session],
    database_url: str,
    spot: uuid.UUID,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.create_scanner(str(spot), "Main gate", "Guard phone", database_url=database_url) == 0
    assert (
        cli.create_scanner(str(spot), "Main gate", "Second phone", database_url=database_url) == 0
    )
    output = capsys.readouterr().out.splitlines()
    keys = [line for line in output if line.startswith("pek_")]
    assert len(keys) == 2
    with session_factory() as session:
        assert len(session.scalars(select(Gate)).all()) == 1  # the gate is reused
        hashes = set(session.scalars(select(ScannerDevice.api_key_hash)))
    assert hashes == {hashlib.sha256(key.encode()).hexdigest() for key in keys}
    [audited, _] = audits(session_factory, "scanner_device.create")
    assert audited.actor_id is None and audited.after["by"] == "operator_command"


def test_create_scanner_refuses_unknown_listings(
    session_factory: sessionmaker[Session],
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.create_scanner("nope", "G", "D", database_url=database_url) == 1
    assert cli.create_scanner(str(uuid.uuid4()), "G", "D", database_url=database_url) == 1
    errors = capsys.readouterr().err
    assert "must be a listing id" in errors and "Listing not found." in errors
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["create-scanner", "--listing", str(uuid.uuid4())]) == 1
    finally:
        get_settings.cache_clear()
    with pytest.raises(SystemExit):
        cli.main([])
