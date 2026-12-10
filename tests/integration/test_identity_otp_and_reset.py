"""Phone verification by OTP (AUTH-F2) and password reset (AUTH-F5); spec 18 item 12."""

import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.identity.models import OtpCode, PasswordResetToken, RefreshToken, User
from tests.conftest import RecordingMessenger
from tests.factories import PASSWORD, bearer, create_user

OTP_REQUEST = "/api/v1/auth/otp/request"
OTP_VERIFY = "/api/v1/auth/otp/verify"
FORGOT = "/api/v1/auth/password/forgot"
RESET = "/api/v1/auth/password/reset"
LOGIN = "/api/v1/auth/login"
NEW_PASSWORD = "another-long-passphrase"


def _code(messenger: RecordingMessenger) -> str:
    match = re.search(r"\b(\d{6})\b", messenger.messages[-1].body)
    assert match is not None
    return match.group(1)


def _reset_token(messenger: RecordingMessenger) -> str:
    match = re.search(r"token=([\w-]+)", messenger.messages[-1].body)
    assert match is not None
    return match.group(1)


@pytest.fixture
def phone_user(
    session_factory: sessionmaker[Session], settings: Settings
) -> tuple[dict[str, str], str]:
    user_id = create_user(session_factory, phone="+919876543210")
    return bearer(settings, user_id), str(user_id)


# ---------- AUTH-F2 phone verification ----------


def test_otp_is_texted_stored_hashed_and_verifies_the_phone(
    client: TestClient,
    messenger: RecordingMessenger,
    session_factory: sessionmaker[Session],
    phone_user: tuple[dict[str, str], str],
) -> None:
    headers, _ = phone_user
    response = client.post(OTP_REQUEST, headers=headers)
    assert response.status_code == 202
    assert response.json() == {"expires_in_seconds": 300}
    [message] = messenger.messages
    assert (message.channel, message.to, message.purpose) == ("SMS", "+919876543210", "phone_otp")
    code = _code(messenger)
    with session_factory() as session:
        otp = session.execute(select(OtpCode)).scalar_one()
        assert code not in otp.code_hash
        assert session.execute(select(User.verification_status)).scalar_one() == "PENDING"

    response = client.post(OTP_VERIFY, headers=headers, json={"code": code})
    assert response.status_code == 200, response.text
    assert response.json()["verification_status"] == "VERIFIED"
    assert response.json()["phone_verified_at"] is not None
    with session_factory() as session:
        assert session.execute(select(OutboxEvent.topic)).scalar_one() == "identity.phone_verified"
    # A used code cannot be used again.
    assert client.post(OTP_VERIFY, headers=headers, json={"code": code}).status_code == 400


def test_otp_allows_at_most_5_attempts(
    client: TestClient, messenger: RecordingMessenger, phone_user: tuple[dict[str, str], str]
) -> None:
    headers, _ = phone_user
    client.post(OTP_REQUEST, headers=headers)
    code = _code(messenger)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        response = client.post(OTP_VERIFY, headers=headers, json={"code": wrong})
        assert response.json()["error"]["code"] == "OTP_INVALID"
    response = client.post(OTP_VERIFY, headers=headers, json={"code": code})
    assert response.status_code == 400  # locked after 5 wrong attempts, even with the right code


def test_otp_expires_after_5_minutes(
    client: TestClient,
    messenger: RecordingMessenger,
    phone_user: tuple[dict[str, str], str],
    frozen_clock: datetime,
) -> None:
    headers, _ = phone_user
    client.post(OTP_REQUEST, headers=headers)
    code = _code(messenger)
    clock.advance(timedelta(minutes=5))
    response = client.post(OTP_VERIFY, headers=headers, json={"code": code})
    assert response.json()["error"]["code"] == "OTP_INVALID"


def test_a_new_otp_replaces_the_previous_one(
    client: TestClient, messenger: RecordingMessenger, phone_user: tuple[dict[str, str], str]
) -> None:
    headers, _ = phone_user
    client.post(OTP_REQUEST, headers=headers)
    first = _code(messenger)
    client.post(OTP_REQUEST, headers=headers)
    second = _code(messenger)
    if first != second:
        assert client.post(OTP_VERIFY, headers=headers, json={"code": first}).status_code == 400
    assert client.post(OTP_VERIFY, headers=headers, json={"code": second}).status_code == 200


def test_otp_requests_are_rate_limited(
    client: TestClient, phone_user: tuple[dict[str, str], str]
) -> None:
    headers, _ = phone_user
    for _ in range(3):
        assert client.post(OTP_REQUEST, headers=headers).status_code == 202
    response = client.post(OTP_REQUEST, headers=headers)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMITED"
    assert int(response.headers["retry-after"]) > 0


def test_otp_needs_a_phone_and_an_unverified_one(
    client: TestClient,
    messenger: RecordingMessenger,
    session_factory: sessionmaker[Session],
    settings: Settings,
    phone_user: tuple[dict[str, str], str],
) -> None:
    email_only = bearer(settings, create_user(session_factory, email="e@example.com"))
    assert client.post(OTP_REQUEST, headers=email_only).status_code == 400

    headers, _ = phone_user
    client.post(OTP_REQUEST, headers=headers)
    client.post(OTP_VERIFY, headers=headers, json={"code": _code(messenger)})
    response = client.post(OTP_REQUEST, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "PHONE_ALREADY_VERIFIED",
    )


def test_otp_endpoints_need_a_session(client: TestClient) -> None:
    assert client.post(OTP_REQUEST).status_code == 401
    assert client.post(OTP_VERIFY, json={"code": "123456"}).status_code == 401


def test_sms_provider_failure_is_reported(
    client: TestClient, messenger: RecordingMessenger, phone_user: tuple[dict[str, str], str]
) -> None:
    headers, _ = phone_user
    messenger.fail = True
    response = client.post(OTP_REQUEST, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "PROVIDER_UNAVAILABLE")


# ---------- AUTH-F5 password reset ----------


def test_password_reset_by_email_end_to_end(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="asha@example.com")
    client.post(LOGIN, json={"identifier": "asha@example.com", "password": PASSWORD})

    response = client.post(FORGOT, json={"identifier": "Asha@example.com"})
    assert response.status_code == 202
    [message] = messenger.messages
    assert (message.channel, message.to) == ("EMAIL", "asha@example.com")
    assert "http://parkease.test/reset-password.html?token=" in message.body
    token = _reset_token(messenger)
    with session_factory() as session:
        assert token not in session.execute(select(PasswordResetToken.token_hash)).scalar_one()

    response = client.post(RESET, json={"token": token, "new_password": NEW_PASSWORD})
    assert response.status_code == 204
    assert (
        client.post(
            LOGIN, json={"identifier": "asha@example.com", "password": PASSWORD}
        ).status_code
        == 401
    )
    assert (
        client.post(
            LOGIN, json={"identifier": "asha@example.com", "password": NEW_PASSWORD}
        ).status_code
        == 200
    )
    with session_factory() as session:
        # The session from before the reset was revoked; only the new login's token is live.
        assert session.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count() == 1
        assert session.execute(select(AuditLog.action)).scalar_one() == "user.password_reset"


def test_password_reset_by_phone_is_texted(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="asha@example.com", phone="+919876543210")
    client.post(FORGOT, json={"identifier": "+919876543210"})
    [message] = messenger.messages
    assert (message.channel, message.to) == ("SMS", "+919876543210")


def test_forgot_password_answers_the_same_for_unknown_accounts(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="asha@example.com")
    known = client.post(FORGOT, json={"identifier": "asha@example.com"})
    unknown = client.post(FORGOT, json={"identifier": "nobody@example.com"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert len(messenger.messages) == 1


def test_reset_token_is_single_use(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="asha@example.com")
    client.post(FORGOT, json={"identifier": "asha@example.com"})
    token = _reset_token(messenger)
    assert (
        client.post(RESET, json={"token": token, "new_password": NEW_PASSWORD}).status_code == 204
    )
    response = client.post(RESET, json={"token": token, "new_password": NEW_PASSWORD + "2"})
    assert (response.status_code, response.json()["error"]["code"]) == (400, "RESET_TOKEN_INVALID")


def test_reset_token_expires_after_30_minutes(
    client: TestClient,
    messenger: RecordingMessenger,
    session_factory: sessionmaker[Session],
    frozen_clock: datetime,
) -> None:
    create_user(session_factory, email="asha@example.com")
    client.post(FORGOT, json={"identifier": "asha@example.com"})
    clock.advance(timedelta(minutes=30))
    response = client.post(
        RESET, json={"token": _reset_token(messenger), "new_password": NEW_PASSWORD}
    )
    assert response.status_code == 400


def test_a_new_reset_link_replaces_the_previous_one(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="asha@example.com")
    client.post(FORGOT, json={"identifier": "asha@example.com"})
    first = _reset_token(messenger)
    client.post(FORGOT, json={"identifier": "asha@example.com"})
    assert (
        client.post(RESET, json={"token": first, "new_password": NEW_PASSWORD}).status_code == 400
    )
    second = _reset_token(messenger)
    assert (
        client.post(RESET, json={"token": second, "new_password": NEW_PASSWORD}).status_code == 204
    )


def test_suspended_accounts_get_no_reset_link(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    create_user(session_factory, email="s@example.com", status="SUSPENDED")
    assert client.post(FORGOT, json={"identifier": "s@example.com"}).status_code == 202
    assert messenger.messages == []


def test_reset_needs_a_valid_new_password(client: TestClient) -> None:
    response = client.post(RESET, json={"token": "t" * 43, "new_password": "short"})
    assert response.status_code == 422
