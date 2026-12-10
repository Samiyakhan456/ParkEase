"""What happens to listings when a host's standing changes (HOST-R3, HOST-R4), through the
real outbox dispatcher and the worker's handler registry."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxDispatcher, OutboxEvent
from app.modules.listing import service as listing_service
from app.worker import build_registry
from tests.factories import (
    PASSWORD,
    VERIFICATION_DETAILS,
    bearer,
    create_listing,
    create_user,
    image_bytes,
    listing_payload,
    live_listing,
    review,
)

API = "/api/v1"


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


def _run_worker(session_factory: sessionmaker[Session]) -> int:
    return OutboxDispatcher(session_factory, build_registry()).run_batch()


def _listing(client: TestClient, headers: dict[str, str], listing_id: str) -> dict[str, Any]:
    return dict(client.get(f"{API}/listings/{listing_id}", headers=headers).json())


def test_host_r4_suspension_takes_every_listing_offline(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
    frozen_clock: Any,
) -> None:
    headers, host_id, listing = live_listing(client, settings, session_factory, admin)
    second = create_listing(client, headers)  # a draft, never switched on

    suspended = client.post(
        f"{API}/admin/hosts/{host_id}/suspend", headers=admin, json={"reason": "Fake listings."}
    )
    assert suspended.status_code == 200
    # Immediately: not live any more, because the host lost their standing.
    assert client.get(f"{API}/listings/{listing['id']}").status_code == 404
    assert _listing(client, admin, listing["id"])["is_active"] is True  # not yet switched off

    assert _run_worker(session_factory) > 0

    after = _listing(client, admin, listing["id"])
    assert (after["is_active"], after["is_live"]) == (False, False)
    assert _listing(client, admin, second["id"])["is_active"] is False
    with session_factory() as session:
        row = session.execute(
            select(AuditLog).where(
                AuditLog.entity_id == listing["id"], AuditLog.action == "listing.deactivated"
            )
        ).scalar_one()
        topics = session.execute(select(OutboxEvent.topic)).scalars().all()
    assert row.actor_id is None  # done by the system
    assert row.after == {"is_active": False, "reason": "host.suspended"}
    assert "listing.deactivated" in topics  # announced for search caches (Gate 3)

    # A suspended host can no longer manage listings or their photos.
    lid = listing["id"]
    edit = client.patch(f"{API}/listings/{lid}", headers=headers, json={"capacity": 4})
    create = client.post(f"{API}/listings", headers=headers, json=listing_payload())
    photo = client.post(
        f"{API}/listings/{lid}/images",
        headers=headers,
        files={"file": ("p.jpg", image_bytes(), "image/jpeg")},
    )
    removal = client.delete(f"{API}/listings/{lid}/images/{uuid.uuid4()}", headers=headers)
    assert edit.status_code == create.status_code == photo.status_code == 403
    assert removal.status_code == 403

    # Running the worker again changes nothing (handlers are idempotent).
    _run_worker(session_factory)
    with session_factory() as session:
        count = session.execute(
            select(AuditLog).where(AuditLog.action == "listing.deactivated")
        ).all()
    assert len(count) == 1


def test_host_r3_listings_stay_live_during_reverification_and_go_offline_on_rejection(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    headers, host_id, listing = live_listing(client, settings, session_factory, admin)
    changed = client.put(
        f"{API}/hosts/me/verification",
        headers=headers,
        json={**VERIFICATION_DETAILS, "identity_number": "ZZZZZ9999Z"},
    )
    assert changed.json()["verification_status"] == "PENDING"
    _run_worker(session_factory)

    public = client.get(f"{API}/listings/{listing['id']}")
    assert public.status_code == 200 and public.json()["is_live"] is True
    # While re-verifying, the host cannot switch further listings on.
    draft = create_listing(client, headers)
    client.post(f"{API}/admin/listings/{draft['id']}/moderate", headers=admin,
                json={"action": "verify"})  # fmt: skip
    refused = client.post(f"{API}/listings/{draft['id']}/activate", headers=headers)
    assert refused.json()["error"]["code"] == "HOST_NOT_VERIFIED"

    review(client, admin, host_id, "start_review")
    assert client.get(f"{API}/listings/{listing['id']}").status_code == 200
    review(client, admin, host_id, "reject", reason="The new ID does not match.")
    assert client.get(f"{API}/listings/{listing['id']}").status_code == 404
    _run_worker(session_factory)
    assert _listing(client, admin, listing["id"])["is_active"] is False


def test_account_suspension_takes_the_listings_offline(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    headers, _, listing = live_listing(client, settings, session_factory, admin)
    user_id = client.get(f"{API}/users/me", headers=headers).json()["id"]
    response = client.post(
        f"{API}/admin/users/{user_id}/suspend", headers=admin, json={"reason": "Chargebacks."}
    )
    assert response.status_code == 200
    _run_worker(session_factory)
    assert _listing(client, admin, listing["id"])["is_active"] is False


def test_account_deactivation_takes_the_listings_offline(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    headers, _, listing = live_listing(client, settings, session_factory, admin)
    closed = client.post(
        f"{API}/users/me/deactivate", headers=headers, json={"current_password": PASSWORD}
    )
    assert closed.status_code == 204
    _run_worker(session_factory)
    assert _listing(client, admin, listing["id"])["is_active"] is False


def test_closing_an_account_without_host_profile_is_handled(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
) -> None:
    headers = bearer(settings, create_user(session_factory))
    client.post(f"{API}/users/me/deactivate", headers=headers, json={"current_password": PASSWORD})
    assert _run_worker(session_factory) == 1
    with session_factory() as session:
        assert session.execute(select(OutboxEvent.status)).scalars().all() == ["DONE"]


def test_deactivate_all_for_host_with_nothing_active_does_nothing(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        assert listing_service.deactivate_all_for_host(session, uuid.uuid4(), "test") == 0
