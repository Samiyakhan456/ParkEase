"""Test data helpers. Users are inserted directly (one Argon2 hash computed per run) so tests
that only need "a driver" or "an admin" stay fast; the registration endpoint has its own tests."""

import uuid
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import create_access_token
from app.core.config import Settings
from app.modules.identity.models import User, UserRole
from app.modules.identity.passwords import hash_password

PASSWORD = "correct-horse-battery-staple"  # test-only value
_PASSWORD_HASH = hash_password(PASSWORD)


def create_user(
    session_factory: sessionmaker[Session],
    *,
    roles: Iterable[str] = ("DRIVER",),
    status: str = "ACTIVE",
    email: str | None = None,
    phone: str | None = None,
    name: str = "Test User",
) -> uuid.UUID:
    user_id = uuid.uuid4()
    if email is None and phone is None:
        email = f"user-{user_id.hex[:12]}@example.com"
    with session_factory() as session:
        session.add(
            User(
                id=user_id,
                name=name,
                email=email,
                phone=phone,
                password_hash=_PASSWORD_HASH,
                status=status,
                roles=[UserRole(role=role) for role in roles],
            )
        )
        session.commit()
    return user_id


def bearer(settings: Settings, user_id: uuid.UUID) -> dict[str, str]:
    token, _ = create_access_token(user_id, settings.jwt_secret, timedelta(minutes=15))
    return {"Authorization": f"Bearer {token}"}
