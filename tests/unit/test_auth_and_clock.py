"""Access tokens (AUTH-F4) and the test clock (spec 6.4)."""

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core import clock
from app.core.auth import create_access_token, read_access_token
from app.core.errors import AppError

SECRET = "unit-test-secret-" * 3


def test_access_token_round_trip(frozen_clock: datetime) -> None:
    user_id = uuid.uuid4()
    token, expires_at = create_access_token(user_id, SECRET, timedelta(minutes=15))
    assert expires_at == frozen_clock + timedelta(minutes=15)
    assert read_access_token(token, SECRET) == user_id
    claims = jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_exp": False})
    assert set(claims) == {"sub", "typ", "iat", "exp", "jti"}  # no roles or personal data


@pytest.mark.parametrize(
    "claims",
    [
        {"sub": str(uuid.UUID(int=1)), "typ": "refresh", "iat": 1, "exp": 4102444800},
        {"sub": "not-a-uuid", "typ": "access", "iat": 1, "exp": 4102444800},
        {"sub": str(uuid.UUID(int=1)), "typ": "access", "iat": 1},  # no exp
    ],
    ids=["wrong-type", "bad-subject", "missing-exp"],
)
def test_tokens_with_bad_claims_are_unauthenticated(claims: dict[str, object]) -> None:
    with pytest.raises(AppError) as raised:
        read_access_token(jwt.encode(claims, SECRET, algorithm="HS256"), SECRET)
    assert raised.value.code == "UNAUTHENTICATED"


def test_token_expiry_follows_the_app_clock(frozen_clock: datetime) -> None:
    token, _ = create_access_token(uuid.uuid4(), SECRET, timedelta(minutes=15))
    clock.advance(timedelta(minutes=15))
    with pytest.raises(AppError) as raised:
        read_access_token(token, SECRET)
    assert (raised.value.code, raised.value.status_code) == ("TOKEN_EXPIRED", 401)


def test_clock_freezes_advances_and_unfreezes() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    clock.freeze(at)
    try:
        assert clock.now() == at
        clock.advance(timedelta(hours=1))
        assert clock.now() == at + timedelta(hours=1)
    finally:
        clock.unfreeze()
    assert abs(clock.now() - datetime.now(UTC)) < timedelta(seconds=5)


def test_clock_rejects_naive_times_and_advancing_when_not_frozen() -> None:
    with pytest.raises(ValueError):
        clock.freeze(datetime(2026, 1, 1))
    with pytest.raises(RuntimeError):
        clock.advance(timedelta(seconds=1))
