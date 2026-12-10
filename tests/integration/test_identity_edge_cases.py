"""Edge cases: racing duplicate contacts, password-hash upgrades, late resets, worker outages."""

import re
import threading
import time

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.identity import service
from app.modules.identity.models import User
from app.worker import run
from tests.conftest import UNREACHABLE_DATABASE_URL, RecordingMessenger, make_settings
from tests.factories import PASSWORD, bearer, create_user


@pytest.fixture
def no_precheck(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate two requests that both passed the 'is this email free?' check."""
    monkeypatch.setattr(service, "_ensure_contact_free", lambda *args, **kwargs: None)


def test_racing_registration_with_the_same_email_is_a_conflict_not_a_crash(
    client: TestClient, session_factory: sessionmaker[Session], no_precheck: None
) -> None:
    create_user(session_factory, email="asha@example.com")
    response = client.post(
        "/api/v1/auth/register",
        json={"name": "B", "email": "asha@example.com", "password": "pass-word-123"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (409, "ACCOUNT_EXISTS")


def test_racing_profile_change_to_a_taken_phone_is_a_conflict_not_a_crash(
    client: TestClient,
    session_factory: sessionmaker[Session],
    settings: Settings,
    no_precheck: None,
) -> None:
    create_user(session_factory, phone="+919000000001")
    user_id = create_user(session_factory, email="asha@example.com")
    response = client.patch(
        "/api/v1/users/me",
        headers=bearer(settings, user_id),
        # The password change makes an UPDATE run first, so the conflict surfaces on autoflush.
        json={
            "phone": "+919000000001",
            "new_password": "pass-word-456",
            "current_password": PASSWORD,
        },
    )
    assert (response.status_code, response.json()["error"]["code"]) == (409, "ACCOUNT_EXISTS")


def test_login_with_an_identifier_that_is_neither_email_nor_phone(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"identifier": "asha", "password": "pass-word-123"}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (401, "UNAUTHENTICATED")


def test_login_upgrades_a_password_hash_made_with_weaker_parameters(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    user_id = create_user(session_factory, email="asha@example.com")
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        user.password_hash = weak
        session.commit()
    response = client.post(
        "/api/v1/auth/login", json={"identifier": "asha@example.com", "password": PASSWORD}
    )
    assert response.status_code == 200
    with session_factory() as session:
        upgraded = session.execute(select(User.password_hash)).scalar_one()
    assert upgraded != weak
    assert "m=65536" in upgraded


def test_reset_link_stops_working_if_the_account_is_suspended_meanwhile(
    client: TestClient, messenger: RecordingMessenger, session_factory: sessionmaker[Session]
) -> None:
    user_id = create_user(session_factory, email="asha@example.com")
    client.post("/api/v1/auth/password/forgot", json={"identifier": "asha@example.com"})
    token = re.search(r"token=([\w-]+)", messenger.messages[-1].body).group(1)  # type: ignore[union-attr]
    with session_factory() as session:
        user = session.get(User, user_id)
        assert user is not None
        user.status = "SUSPENDED"
        session.commit()
    response = client.post(
        "/api/v1/auth/password/reset", json={"token": token, "new_password": "pass-word-789"}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (400, "RESET_TOKEN_INVALID")


def test_create_admin_twice_keeps_a_single_admin_role(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        first, created = service.create_admin(
            session, email="ops@example.com", name="Ops", password=PASSWORD
        )
        again, created_again = service.create_admin(
            session, email="ops@example.com", name="Ops", password=None
        )
    assert (first, created) == (again, True) and created_again is False
    with session_factory() as session:
        user = session.get(User, first)
        assert user is not None
        assert [r.role for r in user.roles] == ["ADMIN"]


def test_worker_survives_a_database_outage(capsys: pytest.CaptureFixture[str]) -> None:
    stop = threading.Event()
    worker = threading.Thread(
        target=run,
        args=(make_settings(database_url=UNREACHABLE_DATABASE_URL, worker_poll_seconds=0.05), stop),
    )
    worker.start()
    time.sleep(0.5)
    stop.set()
    worker.join(timeout=10)
    assert not worker.is_alive()
    output = capsys.readouterr().out
    assert '"event": "worker.batch_failed"' in output
    assert '"event": "worker.stopped"' in output
