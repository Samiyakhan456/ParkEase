"""Profile management (AUTH-F6, R3), deactivation and admin suspension (AUTH-F8, R4)."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.identity.models import RefreshToken, User
from tests.factories import PASSWORD, bearer, create_user

ME = "/api/v1/users/me"
DEACTIVATE = "/api/v1/users/me/deactivate"
LOGIN = "/api/v1/auth/login"
NEW_PASSWORD = "yet-another-passphrase"


def _audit(session_factory: sessionmaker[Session]) -> list[AuditLog]:
    with session_factory() as session:
        return list(session.execute(select(AuditLog).order_by(AuditLog.id)).scalars())


def _user(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> User:
    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        return user


@pytest.fixture
def driver(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return create_user(session_factory, email="asha@example.com", phone="+919876543210")


# ---------- AUTH-F6 profile ----------


def test_get_me_returns_the_profile_without_secrets(
    client: TestClient, settings: Settings, driver: uuid.UUID
) -> None:
    response = client.get(ME, headers=bearer(settings, driver))
    assert response.status_code == 200
    data = response.json()
    assert (data["email"], data["phone"], data["roles"]) == (
        "asha@example.com",
        "+919876543210",
        ["DRIVER"],
    )
    assert "password_hash" not in data and "suspended_reason" not in data


def test_name_can_change_without_the_current_password(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    response = client.patch(ME, headers=bearer(settings, driver), json={"name": "  Asha R.  "})
    assert (response.status_code, response.json()["name"]) == (200, "Asha R.")
    assert _audit(session_factory) == []


@pytest.mark.parametrize(
    "change",
    [{"email": "new@example.com"}, {"phone": "+919000000001"}, {"new_password": NEW_PASSWORD}],
    ids=["email", "phone", "password"],
)
def test_sensitive_changes_need_the_current_password_AUTH_R3(
    client: TestClient, settings: Settings, driver: uuid.UUID, change: dict[str, Any]
) -> None:
    headers = bearer(settings, driver)
    missing = client.patch(ME, headers=headers, json=change)
    wrong = client.patch(
        ME, headers=headers, json={**change, "current_password": "not-my-password"}
    )
    for response in (missing, wrong):
        assert response.status_code == 403
        assert response.json()["error"]["details"] == {"field": "current_password"}
    right = client.patch(ME, headers=headers, json={**change, "current_password": PASSWORD})
    assert right.status_code == 200, right.text


def test_changing_email_or_phone_resets_its_verification_and_is_audited(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        user = session.get(User, driver)
        assert user is not None
        user.phone_verified_at = user.created_at
        user.verification_status = "VERIFIED"
        session.commit()

    response = client.patch(
        ME,
        headers=bearer(settings, driver),
        json={"email": "NEW@example.com", "phone": "+919000000001", "current_password": PASSWORD},
    )
    data = response.json()
    assert (data["email"], data["phone"]) == ("new@example.com", "+919000000001")
    assert (data["email_verified_at"], data["phone_verified_at"]) == (None, None)
    assert data["verification_status"] == "NOT_SUBMITTED"
    [row] = _audit(session_factory)
    assert row.action == "user.contact_changed"
    assert row.before == {"email": "asha@example.com", "phone": "+919876543210"}
    assert row.after == {"email": "new@example.com", "phone": "+919000000001"}
    assert row.request_id == response.headers["x-request-id"]


def test_email_already_used_by_someone_else_is_a_conflict(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    create_user(session_factory, email="taken@example.com")
    response = client.patch(
        ME,
        headers=bearer(settings, driver),
        json={"email": "taken@example.com", "current_password": PASSWORD},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (409, "ACCOUNT_EXISTS")


def test_password_change_signs_out_every_device(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    client.post(LOGIN, json={"identifier": "asha@example.com", "password": PASSWORD})
    response = client.patch(
        ME,
        headers=bearer(settings, driver),
        json={"new_password": NEW_PASSWORD, "current_password": PASSWORD},
    )
    assert response.status_code == 200
    with session_factory() as session:
        assert session.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count() == 0
    assert client.post("/api/v1/auth/refresh").status_code == 401
    assert (
        client.post(
            LOGIN, json={"identifier": "asha@example.com", "password": NEW_PASSWORD}
        ).status_code
        == 200
    )
    assert [row.action for row in _audit(session_factory)] == ["user.password_changed"]


def test_profile_updates_reject_unknown_fields(
    client: TestClient, settings: Settings, driver: uuid.UUID
) -> None:
    response = client.patch(ME, headers=bearer(settings, driver), json={"roles": ["ADMIN"]})
    assert response.status_code == 422


# ---------- AUTH-F8 deactivation ----------


def test_user_can_deactivate_their_own_account_with_their_password(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    headers = bearer(settings, driver)
    assert (
        client.post(
            DEACTIVATE, headers=headers, json={"current_password": "wrong-password"}
        ).status_code
        == 403
    )
    response = client.post(DEACTIVATE, headers=headers, json={"current_password": PASSWORD})
    assert response.status_code == 204
    assert client.get(ME, headers=headers).status_code == 401
    assert (
        client.post(
            LOGIN, json={"identifier": "asha@example.com", "password": PASSWORD}
        ).status_code
        == 401
    )
    [row] = _audit(session_factory)
    assert (row.action, row.before["status"], row.after["status"]) == (
        "user.deactivated",
        "ACTIVE",
        "DEACTIVATED",
    )


# ---------- AUTH-F8 suspension, AUTH-R4 audit ----------


def _suspend(
    client: TestClient, headers: dict[str, str], user_id: uuid.UUID, reason: str = "Chargebacks"
) -> Any:
    return client.post(
        f"/api/v1/admin/users/{user_id}/suspend", headers=headers, json={"reason": reason}
    )


def test_admin_suspension_is_audited_with_before_and_after_AUTH_R4(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    admin_id = create_user(session_factory, roles=("ADMIN",))
    client.post(LOGIN, json={"identifier": "asha@example.com", "password": PASSWORD})

    response = _suspend(
        client, {**bearer(settings, admin_id), "X-Request-ID": "req-suspend-1"}, driver
    )

    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["suspended_reason"]) == (
        "SUSPENDED",
        "Chargebacks",
    )
    [row] = _audit(session_factory)
    assert (row.actor_id, row.actor_role, row.action, row.entity_id) == (
        admin_id,
        "ADMIN",
        "user.suspended",
        str(driver),
    )
    assert row.before == {"status": "ACTIVE", "suspended_reason": None}
    assert row.after == {"status": "SUSPENDED", "suspended_reason": "Chargebacks"}
    assert row.request_id == "req-suspend-1"
    with session_factory() as session:
        assert session.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count() == 0
        assert session.execute(select(OutboxEvent.payload)).scalar_one() == {
            "user_id": str(driver),
            "by": str(admin_id),
        }
    assert (
        client.get(ME, headers=bearer(settings, driver)).json()["error"]["code"]
        == "ACCOUNT_SUSPENDED"
    )


def test_admin_reactivation_is_audited_AUTH_R4(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    user_id = create_user(session_factory, status="SUSPENDED")
    response = client.post(f"/api/v1/admin/users/{user_id}/reactivate", headers=admin)
    assert (response.status_code, response.json()["status"]) == (200, "ACTIVE")
    assert response.json()["suspended_reason"] is None
    assert [row.action for row in _audit(session_factory)] == ["user.reactivated"]
    again = client.post(f"/api/v1/admin/users/{user_id}/reactivate", headers=admin)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "INVALID_TRANSITION")


@pytest.mark.parametrize("roles", [("DRIVER",), ("HOST",), ("DRIVER", "HOST")])
def test_only_admins_can_suspend(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
    roles: tuple[str, ...],
) -> None:
    caller = bearer(settings, create_user(session_factory, roles=roles))
    response = _suspend(client, caller, driver)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "FORBIDDEN")
    assert _suspend(client, {}, driver).status_code == 401
    assert _user(session_factory, driver).status == "ACTIVE"
    assert _audit(session_factory) == []


def test_suspension_edge_cases(
    client: TestClient,
    settings: Settings,
    driver: uuid.UUID,
    session_factory: sessionmaker[Session],
) -> None:
    admin_id = create_user(session_factory, roles=("ADMIN",))
    admin = bearer(settings, admin_id)
    assert _suspend(client, admin, admin_id).status_code == 403  # not yourself
    assert _suspend(client, admin, uuid.uuid4()).status_code == 404
    assert _suspend(client, admin, driver).status_code == 200
    again = _suspend(client, admin, driver)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "INVALID_TRANSITION")
    assert (
        client.post(
            f"/api/v1/admin/users/{driver}/suspend", headers=admin, json={"reason": ""}
        ).status_code
        == 422
    )
