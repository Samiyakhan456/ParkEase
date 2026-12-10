"""QR passes (spec 12.1, 12.3: QR-F1, QR-F7, QR-R1, QR-R3, QR-R9) against real PostgreSQL:
issued for confirmed bookings only and shown only to their driver, revoked by cancellation or
by the host or an admin, valid across a key rotation; and the host's earnings released when a
booking completes (spec 8.12)."""

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher
from app.main import create_app
from app.modules.access import tokens
from app.modules.access.models import QrCredential
from app.modules.access.schemas import IDENTITY_NOTICE
from app.modules.booking.models import Booking
from app.modules.payment import service as payment_service
from app.modules.payment.models import LedgerEntry
from app.worker import build_registry
from tests.conftest import make_settings
from tests.factories import (
    bearer,
    create_user,
    insert_booking,
    insert_host,
    insert_listing,
    owner_headers,
    paid_booking,
    qr_pass,
    qr_token,
    scan,
    scanner_key,
    window,
)

API = "/api/v1"
LAT, LNG = 19.0596, 72.8295
ROTATED = "a-second-signing-secret-for-rotation-tests"


@pytest.fixture
def spot(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_listing(session_factory, insert_host(session_factory), LAT, LNG)


@pytest.fixture
def driver_id(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory)


@pytest.fixture
def driver(settings: Settings, driver_id: uuid.UUID) -> dict[str, str]:
    return bearer(settings, driver_id)


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def times(frozen_clock: datetime) -> tuple[datetime, datetime]:
    start = frozen_clock + timedelta(hours=1)
    return start, start + timedelta(hours=2)


def credentials(session_factory: sessionmaker[Session]) -> list[QrCredential]:
    with session_factory() as session:
        return list(session.scalars(select(QrCredential)))


def run_outbox(session_factory: sessionmaker[Session]) -> None:
    OutboxDispatcher(session_factory, build_registry()).run_batch()


def audits(session_factory: sessionmaker[Session], action: str) -> list[AuditLog]:
    with session_factory() as session:
        return list(session.scalars(select(AuditLog).where(AuditLog.action == action)))


# ---------- the pass (QR-F1) ----------


def test_only_the_driver_sees_the_pass_QR_F1(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    start, end = times
    booking_id = insert_booking(session_factory, spot, driver_id, start, end)
    response = qr_pass(client, driver, booking_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["booking_id"] == str(booking_id)
    assert body["notice"] == IDENTITY_NOTICE
    assert body["qr_svg"].startswith("data:image/svg+xml")
    assert "<svg" not in body["qr_svg"][:30]  # a data URI for an <img>, never inline markup
    assert datetime.fromisoformat(body["valid_from"]) == start - timedelta(minutes=15)
    assert datetime.fromisoformat(body["valid_until"]) == end + timedelta(hours=24)
    assert datetime.fromisoformat(body["entry_opens"]) == start - timedelta(minutes=15)
    assert datetime.fromisoformat(body["entry_closes"]) == end

    claims = tokens.verify(body["token"], settings.qr_secret_map)
    [credential] = credentials(session_factory)
    assert claims == tokens.Claims(
        booking_id=booking_id,
        token_id=credential.id,
        valid_from=int((start - timedelta(minutes=15)).timestamp()),
        valid_until=int((end + timedelta(hours=24)).timestamp()),
        kid=settings.qr_active_kid,
    )
    with session_factory() as session:
        linked = session.get(Booking, booking_id)
        assert linked is not None and linked.qr_credential_id == credential.id

    # The same pass every time it is opened: one credential per booking.
    assert qr_pass(client, driver, booking_id).json()["token"] == body["token"]
    assert len(credentials(session_factory)) == 1

    stranger = bearer(settings, create_user(session_factory))
    host = owner_headers(settings, session_factory, spot)
    for headers in (stranger, host):
        refused = qr_pass(client, headers, booking_id)
        assert (refused.status_code, refused.json()["error"]["code"]) == (404, "NOT_FOUND")
    assert qr_pass(client, {}, booking_id).status_code == 401
    assert qr_pass(client, driver, uuid.uuid4()).status_code == 404


def test_a_booking_made_before_passes_existed_gets_the_default_window(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    """Snapshots from before Gate 6 have no access terms: the defaults apply (D54)."""
    start, end = times
    booking_id = insert_booking(session_factory, spot, driver_id, start, end)
    with session_factory() as session:
        session.execute(
            text(
                "UPDATE bookings SET pricing_snapshot = pricing_snapshot"
                " - 'entry_early_minutes' - 'exit_allowance_hours' WHERE id = :id"
            ),
            {"id": booking_id},
        )
        session.commit()
    body = qr_pass(client, driver, booking_id).json()
    assert datetime.fromisoformat(body["valid_from"]) == start - timedelta(minutes=15)
    assert datetime.fromisoformat(body["valid_until"]) == end + timedelta(hours=24)
    key = scanner_key(session_factory, spot)
    clock.freeze(start - timedelta(minutes=15))
    assert scan(client, key, body["token"], "ENTRY")["access_granted"]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("PENDING", "Pay for this booking to get its pass."),
        ("FAILED", "This booking was not paid, so it has no pass."),
        ("EXPIRED", "This booking's hold ended before it was paid, so it has no pass."),
        ("CANCELLED", "This booking was cancelled, so its pass no longer works."),
        ("COMPLETED", "This booking has ended."),
    ],
)
def test_no_pass_for_a_booking_that_is_not_confirmed_QR_R1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
    status: str,
    message: str,
) -> None:
    booking_id = insert_booking(
        session_factory,
        spot,
        driver_id,
        *times,
        status=status,
        reserved_until=clock.now() + timedelta(minutes=10) if status == "PENDING" else None,
    )
    refused = qr_pass(client, driver, booking_id)
    assert refused.status_code == 409
    assert refused.json()["error"] | {"request_id": None} == {
        "code": "BOOKING_NOT_CONFIRMED",
        "message": message,
        "details": {"status": status},
        "request_id": None,
    }
    assert credentials(session_factory) == []


def test_a_paid_booking_gets_its_pass_from_the_confirmed_event_QR_F1(
    client: TestClient,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver: dict[str, str],
    frozen_clock: datetime,
) -> None:
    start, end = window(frozen_clock)
    booking, _ = paid_booking(client, driver, spot, start, end)
    assert credentials(session_factory) == []
    run_outbox(session_factory)  # payment.captured -> booking.confirmed -> the pass
    [credential] = credentials(session_factory)
    assert (credential.booking_id, credential.status, credential.kid) == (
        uuid.UUID(booking["id"]),
        "ACTIVE",
        "k1",
    )
    run_outbox(session_factory)  # nothing left to do, and nothing issued twice
    assert len(credentials(session_factory)) == 1
    assert tokens.verify(qr_token(client, driver, booking["id"]), {"k1": _dev_secret(client)})


def _dev_secret(client: TestClient) -> str:
    settings: Settings = client.app.state.settings  # type: ignore[attr-defined]
    return settings.qr_secret_map["k1"]


# ---------- revocation (QR-F7, QR-R9) ----------


def test_cancelling_a_booking_revokes_its_pass_QR_R9(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    start, end = window(frozen_clock)
    driver = bearer(settings, driver_id)
    booking, _ = paid_booking(client, driver, spot, start, end)
    token = qr_token(client, driver, booking["id"])
    cancelled = client.post(f"{API}/bookings/{booking['id']}/cancel", headers=driver)
    assert cancelled.status_code == 200, cancelled.text
    run_outbox(session_factory)  # booking.cancelled -> revoked (and refunded)
    [credential] = credentials(session_factory)
    assert (credential.status, credential.revoke_reason) == ("REVOKED", "booking_cancelled")
    assert credential.revoked_at == frozen_clock
    clock.freeze(start)
    key = scanner_key(session_factory, spot)
    assert scan(client, key, token, "ENTRY")["reason"] == "QR_REVOKED"
    assert qr_pass(client, bearer(settings, driver_id), booking["id"]).json()["error"]["code"] == (
        "BOOKING_NOT_CONFIRMED"
    )


def test_the_host_or_an_admin_revokes_a_pass_QR_F7_QR_R9(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    token = qr_token(client, driver, booking_id)
    url = f"{API}/bookings/{booking_id}/qr/revoke"
    reason = {"reason": "Driver reported the phone stolen"}

    other_host = owner_headers(
        settings,
        session_factory,
        insert_listing(session_factory, insert_host(session_factory), LAT, LNG),
    )
    assert client.post(url, headers=other_host, json=reason).status_code == 404
    assert client.post(url, headers=driver, json=reason).status_code == 403
    assert client.post(url, headers=admin, json={"reason": "x"}).status_code == 422
    assert client.post(url, headers=admin, json={}).status_code == 422

    host = owner_headers(settings, session_factory, spot)
    revoked = client.post(url, headers=host, json=reason)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json() == {
        "booking_id": str(booking_id),
        "status": "REVOKED",
        "revoked_at": clock.now().isoformat().replace("+00:00", "Z"),
        "revoke_reason": reason["reason"],
    }
    again = client.post(url, headers=admin, json={"reason": "Second try"})
    assert again.json() == revoked.json()  # already revoked: unchanged, not audited again
    [audited] = audits(session_factory, "qr.revoke")
    assert (audited.actor_role, audited.entity_id) == ("HOST", str(booking_id))
    assert audited.after == {"pass": "REVOKED", "reason": reason["reason"]}

    clock.freeze(times[0])
    assert scan(client, scanner_key(session_factory, spot), token, "ENTRY")["reason"] == (
        "QR_REVOKED"
    )
    shown = qr_pass(client, bearer(settings, driver_id), booking_id)
    assert (shown.status_code, shown.json()["error"]["code"]) == (409, "QR_REVOKED")
    assert shown.json()["error"]["details"] == {"reason": reason["reason"]}


def test_an_admin_can_revoke_a_pass_before_it_was_ever_shown_QR_F7(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    admin: dict[str, str],
    times: tuple[datetime, datetime],
) -> None:
    booking_id = insert_booking(session_factory, spot, driver_id, *times)
    revoked = client.post(
        f"{API}/bookings/{booking_id}/qr/revoke", headers=admin, json={"reason": "Fraud check"}
    )
    assert revoked.status_code == 200, revoked.text
    [credential] = credentials(session_factory)
    assert credential.status == "REVOKED"  # so no working pass is issued later
    assert qr_pass(client, driver, booking_id).json()["error"]["code"] == "QR_REVOKED"
    [audited] = audits(session_factory, "qr.revoke")
    assert audited.actor_role == "ADMIN"
    pending = insert_booking(
        session_factory,
        spot,
        driver_id,
        times[1] + timedelta(hours=1),
        times[1] + timedelta(hours=2),
        status="PENDING",
        reserved_until=clock.now() + timedelta(minutes=10),
    )
    refused = client.post(
        f"{API}/bookings/{pending}/qr/revoke", headers=admin, json={"reason": "Fraud check"}
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "BOOKING_NOT_CONFIRMED")


# ---------- key rotation (spec 12.1) ----------


def _app(settings: Settings, tmp_path: Path, **qr: Any) -> TestClient:
    return TestClient(
        create_app(
            make_settings(
                database_url=settings.database_url,
                storage_dir=tmp_path / "uploads",
                private_storage_dir=tmp_path / "private",
                **qr,
            )
        )
    )


def test_passes_survive_a_key_rotation_QR_R3(
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    driver: dict[str, str],
    times: tuple[datetime, datetime],
    tmp_path: Path,
) -> None:
    old = settings.qr_secret_map["k1"]
    key = scanner_key(session_factory, spot)
    first = insert_booking(session_factory, spot, driver_id, *times)
    second = insert_booking(session_factory, spot, driver_id, *times, slot_index=2)
    with _app(settings, tmp_path, qr_secrets=json.dumps({"k1": old})) as client:
        first_token = qr_token(client, driver, first)
        second_token = qr_token(client, driver, second)

    # k2 signs new passes; k1 passes still verify until they expire.
    both = json.dumps({"k1": old, "k2": ROTATED})
    with _app(settings, tmp_path, qr_secrets=both, qr_active_kid="k2") as client:
        third = insert_booking(session_factory, spot, driver_id, *times, slot_index=3)
        assert tokens.verify(qr_token(client, driver, third), {"k2": ROTATED}).kid == "k2"
        assert qr_token(client, driver, first) == first_token  # unchanged while k1 exists
        clock.freeze(times[0])
        assert scan(client, key, first_token, "ENTRY")["access_granted"]

    # k1 removed: its tokens stop working, and opening the pass again re-signs it with k2.
    with _app(
        settings, tmp_path, qr_secrets=json.dumps({"k2": ROTATED}), qr_active_kid="k2"
    ) as client:
        assert scan(client, key, second_token, "ENTRY")["reason"] == "INVALID_SIGNATURE"
        renewed = qr_token(client, bearer(settings, driver_id), second)
        assert tokens.verify(renewed, {"k2": ROTATED}).kid == "k2"
        assert scan(client, key, renewed, "ENTRY")["access_granted"]
    with session_factory() as session:
        kids = dict(session.execute(select(QrCredential.booking_id, QrCredential.kid)).all())
    assert kids == {first: "k1", second: "k2", third: "k2"}


# ---------- earnings released on completion (spec 8.12) ----------


def _balances(session_factory: sessionmaker[Session], booking_id: str) -> dict[str, int]:
    with session_factory() as session:
        rows = session.execute(
            select(LedgerEntry.account, LedgerEntry.amount_paise).where(
                LedgerEntry.booking_id == uuid.UUID(booking_id)
            )
        ).all()
    totals: dict[str, int] = {}
    for account, amount in rows:
        totals[account.split(":")[0]] = totals.get(account.split(":")[0], 0) + amount
    return totals


def test_a_completed_bookings_earnings_become_available(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    spot: uuid.UUID,
    driver_id: uuid.UUID,
    frozen_clock: datetime,
) -> None:
    start, end = window(frozen_clock)
    driver = bearer(settings, driver_id)
    booking, intent = paid_booking(client, driver, spot, start, end)
    run_outbox(session_factory)
    token = qr_token(client, driver, booking["id"])
    amount = intent["amount_paise"]
    host_share = amount - amount * 1000 // 10_000  # 10% commission by default
    assert _balances(session_factory, booking["id"])["HOST_PENDING"] == host_share

    key = scanner_key(session_factory, spot)
    clock.freeze(start)
    scan(client, key, token, "ENTRY")
    run_outbox(session_factory)  # checked in: nothing moves yet
    assert "HOST_AVAILABLE" not in _balances(session_factory, booking["id"])
    clock.freeze(end)
    scan(client, key, token, "EXIT")
    run_outbox(session_factory)
    run_outbox(session_factory)
    totals = _balances(session_factory, booking["id"])
    assert (totals["HOST_PENDING"], totals["HOST_AVAILABLE"]) == (0, host_share)
    with session_factory() as session:
        assert payment_service.release_completed_booking(session, uuid.UUID(booking["id"])) == 0
        releases = session.scalars(
            select(LedgerEntry.entry_type).where(LedgerEntry.entry_type == "RELEASE")
        ).all()
    assert len(releases) == 2  # one pair, however often the event is handled

    # A refund after completion comes out of what was released.
    refund = client.post(
        f"{API}/admin/payments/{intent['payment_id']}/refund",
        headers={  # an admin token issued at the new time
            **bearer(settings, create_user(session_factory, roles=("ADMIN",))),
            "Idempotency-Key": uuid.uuid4().hex,
        },
        json={"amount_paise": 1000, "reason": "Goodwill"},
    )
    assert refund.status_code == 201, refund.text
    with session_factory() as session:
        payment_service.process_refunds(
            session,
            client.app.state.payment_provider,  # type: ignore[attr-defined]
        )
        session.commit()
    totals = _balances(session_factory, booking["id"])
    assert totals["HOST_PENDING"] == 0
    assert totals["HOST_AVAILABLE"] == host_share - 900
