"""Registration, login, access tokens, refresh rotation and logout (AUTH-F1, F3, F4, R1, R2)."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.identity.models import RefreshToken, User
from app.modules.identity.router import REFRESH_COOKIE
from tests.factories import PASSWORD, bearer, create_user

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/users/me"
NEW_PASSWORD = "a-brand-new-passphrase"


def _register(client: TestClient, **fields: Any) -> dict[str, Any]:
    body = {"name": "Asha Rao", "password": NEW_PASSWORD, **fields}
    response = client.post(REGISTER, json=body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


def _use_cookie(client: TestClient, value: str) -> None:
    """Make `value` the only refresh cookie the client sends."""
    client.cookies.clear()
    client.cookies.set(REFRESH_COOKIE, value, path="/api/v1/auth")


def _topics(session_factory: sessionmaker[Session]) -> list[str]:
    with session_factory() as session:
        return list(session.execute(select(OutboxEvent.topic).order_by(OutboxEvent.id)).scalars())


# ---------- registration (AUTH-F1) ----------


def test_register_with_email_signs_the_user_in_as_a_driver(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    data = _register(client, email="Asha@Example.com")

    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 15 * 60
    assert data["user"]["email"] == "asha@example.com"  # stored lowercased
    assert data["user"]["roles"] == ["DRIVER"]
    assert data["user"]["status"] == "ACTIVE"
    assert data["user"]["verification_status"] == "NOT_SUBMITTED"
    cookie = client.cookies.jar
    [refresh_cookie] = [c for c in cookie if c.name == REFRESH_COOKIE]
    assert refresh_cookie.path == "/api/v1/auth"
    assert refresh_cookie.has_nonstandard_attr("HttpOnly")
    assert (
        client.get(ME, headers={"Authorization": f"Bearer {data['access_token']}"}).json()["id"]
        == data["user"]["id"]
    )
    assert _topics(session_factory) == ["identity.user_registered"]
    with session_factory() as session:
        user = session.execute(select(User)).scalar_one()
        assert user.password_hash.startswith("$argon2id$")
        assert NEW_PASSWORD not in user.password_hash


def test_register_with_phone_only(client: TestClient) -> None:
    data = _register(client, phone="+919876543210")
    assert (data["user"]["phone"], data["user"]["email"]) == ("+919876543210", None)


def test_set_cookie_header_is_httponly_samesite_lax_and_not_secure_in_test(
    client: TestClient,
) -> None:
    response = client.post(
        REGISTER, json={"name": "A", "email": "a@example.com", "password": NEW_PASSWORD}
    )
    header = response.headers["set-cookie"].lower()
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "path=/api/v1/auth" in header
    assert "secure" not in header  # Secure is set in production only (spec 14.1)


@pytest.mark.parametrize(
    "body",
    [
        {"name": "A", "password": NEW_PASSWORD},  # neither email nor phone
        {"name": "A", "email": "a@example.com", "password": "short"},  # < 10 characters
        {"name": "A", "email": "not-an-email", "password": NEW_PASSWORD},
        {"name": "A", "phone": "98765 43210", "password": NEW_PASSWORD},  # not E.164
        {"name": "", "email": "a@example.com", "password": NEW_PASSWORD},
        {"name": "A", "email": "a@example.com", "password": NEW_PASSWORD, "role": "ADMIN"},
    ],
    ids=["no-contact", "short-password", "bad-email", "bad-phone", "empty-name", "unknown-field"],
)
def test_register_rejects_invalid_input(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post(REGISTER, json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert NEW_PASSWORD not in response.text


def test_register_with_a_taken_email_or_phone_is_a_conflict(client: TestClient) -> None:
    _register(client, email="asha@example.com", phone="+919876543210")
    for duplicate in ({"email": "ASHA@example.com"}, {"phone": "+919876543210"}):
        response = client.post(REGISTER, json={"name": "B", "password": NEW_PASSWORD, **duplicate})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ACCOUNT_EXISTS"


# ---------- login (AUTH-F3) ----------


@pytest.mark.parametrize(
    "identifier", ["asha@example.com", " ASHA@example.com ", "+91 98765-43210"]
)
def test_login_by_email_or_phone(client: TestClient, identifier: str) -> None:
    _register(client, email="asha@example.com", phone="+919876543210")
    response = client.post(LOGIN, json={"identifier": identifier, "password": NEW_PASSWORD})
    assert response.status_code == 200, response.text
    assert response.json()["user"]["email"] == "asha@example.com"


def test_login_failure_does_not_reveal_whether_the_account_exists(client: TestClient) -> None:
    _register(client, email="asha@example.com")
    wrong_password = client.post(
        LOGIN, json={"identifier": "asha@example.com", "password": "x" * 12}
    )
    unknown = client.post(LOGIN, json={"identifier": "nobody@example.com", "password": "x" * 12})
    assert wrong_password.status_code == unknown.status_code == 401
    assert wrong_password.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert wrong_password.json()["error"]["code"] == "UNAUTHENTICATED"


def test_suspended_user_cannot_log_in_AUTH_R2(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="s@example.com", status="SUSPENDED")
    response = client.post(LOGIN, json={"identifier": "s@example.com", "password": PASSWORD})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ACCOUNT_SUSPENDED"


def test_deactivated_user_gets_the_generic_login_failure(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="d@example.com", status="DEACTIVATED")
    response = client.post(LOGIN, json={"identifier": "d@example.com", "password": PASSWORD})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


# ---------- access tokens (AUTH-F4) ----------


def test_protected_route_needs_a_bearer_token(client: TestClient) -> None:
    response = client.get(ME)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        jwt.encode({"sub": "x", "typ": "access", "iat": 1, "exp": 4102444800}, "wrong-secret-" * 3),
        jwt.encode(
            {"sub": "x", "typ": "access", "iat": 1, "exp": 4102444800}, None, algorithm="none"
        ),
    ],
    ids=["garbage", "wrong-secret", "alg-none"],
)
def test_forged_or_malformed_tokens_are_rejected(client: TestClient, token: str) -> None:
    response = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


def test_access_token_expires_after_15_minutes(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    frozen_clock: datetime,
) -> None:
    user_id = create_user(session_factory)
    headers = bearer(settings, user_id)
    clock.advance(timedelta(minutes=14, seconds=59))
    assert client.get(ME, headers=headers).status_code == 200
    clock.advance(timedelta(seconds=1))
    response = client.get(ME, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_existing_access_token_stops_working_once_the_user_is_suspended_AUTH_R2(
    client: TestClient, session_factory: sessionmaker[Session], settings: Settings
) -> None:
    user_id = create_user(session_factory)
    headers = bearer(settings, user_id)
    assert client.get(ME, headers=headers).status_code == 200
    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        user.status = "SUSPENDED"
        session.commit()
    response = client.get(ME, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ACCOUNT_SUSPENDED"


def test_token_of_an_unknown_user_is_rejected(client: TestClient, settings: Settings) -> None:
    response = client.get(ME, headers=bearer(settings, uuid.uuid4()))
    assert response.status_code == 401


# ---------- refresh rotation and reuse detection (AUTH-F4) ----------


def test_refresh_rotates_the_refresh_token(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    _register(client, email="asha@example.com")
    first = client.cookies[REFRESH_COOKIE]
    response = client.post(REFRESH)
    assert response.status_code == 200, response.text
    second = client.cookies[REFRESH_COOKIE]
    assert second != first
    assert (
        client.get(
            ME, headers={"Authorization": f"Bearer {response.json()['access_token']}"}
        ).status_code
        == 200
    )
    with session_factory() as session:
        tokens = session.execute(select(RefreshToken)).scalars().all()
        [old] = [t for t in tokens if t.revoked_at is not None]
        [new] = [t for t in tokens if t.revoked_at is None]
        assert old.revoked_at is not None and old.replaced_by == new.id
        assert new.revoked_at is None
        assert first not in {old.token_hash, new.token_hash}  # stored hashed


def test_reusing_a_rotated_refresh_token_revokes_the_whole_family(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    _register(client, email="asha@example.com")
    stolen = client.cookies[REFRESH_COOKIE]
    assert client.post(REFRESH).status_code == 200
    assert client.post(REFRESH).status_code == 200
    current = client.cookies[REFRESH_COOKIE]

    _use_cookie(client, stolen)
    replay = client.post(REFRESH)
    assert replay.status_code == 401
    assert "max-age=0" in replay.headers["set-cookie"].lower()  # the browser drops the cookie

    _use_cookie(client, current)
    assert client.post(REFRESH).status_code == 401  # the legitimate chain is dead too
    with session_factory() as session:
        assert session.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count() == 0
    assert _topics(session_factory)[-1] == "identity.refresh_token_reused"


def test_refresh_without_a_cookie_or_with_an_unknown_one_is_unauthenticated(
    client: TestClient,
) -> None:
    assert client.post(REFRESH).json()["error"]["code"] == "UNAUTHENTICATED"
    _use_cookie(client, "unknown-token")
    assert client.post(REFRESH).status_code == 401


def test_refresh_token_expires_after_7_days(client: TestClient, frozen_clock: datetime) -> None:
    _register(client, email="asha@example.com")
    clock.advance(timedelta(days=7))
    response = client.post(REFRESH)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_suspended_user_cannot_refresh_AUTH_R2(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    _register(client, email="asha@example.com")
    with session_factory() as session:
        user = session.execute(select(User)).scalar_one()
        user.status = "SUSPENDED"
        session.commit()
    response = client.post(REFRESH)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ACCOUNT_SUSPENDED"


# ---------- logout (AUTH-F3) ----------


def test_logout_revokes_the_refresh_token(client: TestClient) -> None:
    _register(client, email="asha@example.com")
    token = client.cookies[REFRESH_COOKIE]
    response = client.post(LOGOUT)
    assert response.status_code == 204
    assert REFRESH_COOKIE not in client.cookies
    _use_cookie(client, token)
    assert client.post(REFRESH).status_code == 401


def test_logout_without_a_session_is_harmless(client: TestClient) -> None:
    assert client.post(LOGOUT).status_code == 204


# ---------- AUTH-R1 ----------


def test_a_user_can_be_both_driver_and_host_AUTH_R1(
    client: TestClient, session_factory: sessionmaker[Session], settings: Settings
) -> None:
    user_id = create_user(session_factory, roles=("DRIVER", "HOST"))
    assert client.get(ME, headers=bearer(settings, user_id)).json()["roles"] == ["DRIVER", "HOST"]
