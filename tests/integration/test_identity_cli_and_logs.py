"""The create-admin command, and the rule that secrets never reach the logs (spec 0 item 6)."""

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import AuditLog
from app.core.config import get_settings
from app.core.errors import AppError
from app.modules.identity import cli, service
from app.modules.identity.models import User
from app.modules.identity.router import REFRESH_COOKIE
from tests.conftest import RecordingMessenger
from tests.factories import create_user

ADMIN_PASSWORD = "operator-pass-phrase"


def _prompts(*answers: str) -> Iterator[str]:
    return iter(answers)


def test_create_admin_creates_an_admin_account(
    session_factory: sessionmaker[Session], database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = _prompts(ADMIN_PASSWORD, ADMIN_PASSWORD)
    code = cli.create_admin(
        "Ops@Example.com", "Ops", database_url=database_url, prompt=lambda _: next(answers)
    )
    assert code == 0
    assert "Created admin ops@example.com" in capsys.readouterr().out
    with session_factory() as session:
        user = session.execute(select(User)).scalar_one()
        assert [r.role for r in user.roles] == ["ADMIN"]
        assert session.execute(select(AuditLog.action)).scalar_one() == "user.admin_created"


def test_create_admin_promotes_an_existing_account_without_asking_for_a_password(
    session_factory: sessionmaker[Session], database_url: str
) -> None:
    create_user(session_factory, email="ops@example.com", roles=("DRIVER",))

    def no_prompt(_: str) -> str:
        raise AssertionError("must not ask for a password")

    assert (
        cli.create_admin("ops@example.com", "Ops", database_url=database_url, prompt=no_prompt) == 0
    )
    with session_factory() as session:
        user = session.execute(select(User)).scalar_one()
        assert sorted(r.role for r in user.roles) == ["ADMIN", "DRIVER"]
        assert session.execute(select(AuditLog.action)).scalar_one() == "user.admin_granted"


@pytest.mark.parametrize(
    "answers",
    [("short", "short"), (ADMIN_PASSWORD, ADMIN_PASSWORD + "x")],
    ids=["too-short", "mismatch"],
)
def test_create_admin_refuses_bad_passwords(
    session_factory: sessionmaker[Session], database_url: str, answers: tuple[str, str]
) -> None:
    replies = iter(answers)
    assert (
        cli.create_admin(
            "ops@example.com", "Ops", database_url=database_url, prompt=lambda _: next(replies)
        )
        == 1
    )
    with session_factory() as session:
        assert session.query(User).count() == 0


def test_cli_entry_point_parses_arguments(
    monkeypatch: pytest.MonkeyPatch, session_factory: sessionmaker[Session], database_url: str
) -> None:
    create_user(session_factory, email="ops@example.com")
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["create-admin", "--email", "ops@example.com"]) == 0
    finally:
        get_settings.cache_clear()
    with pytest.raises(SystemExit):
        cli.main([])


def test_no_password_token_or_code_is_ever_logged(
    client: TestClient, messenger: RecordingMessenger, capsys: pytest.CaptureFixture[str]
) -> None:
    password = "very-secret-passphrase-42"
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "name": "Asha",
            "email": "asha@example.com",
            "phone": "+919876543210",
            "password": password,
        },
    ).json()
    access_token = registered["access_token"]
    first_refresh = client.cookies[REFRESH_COOKIE]
    headers = {"Authorization": f"Bearer {access_token}"}
    client.post("/api/v1/auth/login", json={"identifier": "asha@example.com", "password": password})
    client.post("/api/v1/auth/refresh")
    client.post("/api/v1/auth/otp/request", headers=headers)
    code = re.search(r"\b(\d{6})\b", messenger.messages[-1].body).group(1)  # type: ignore[union-attr]
    client.post("/api/v1/auth/otp/verify", headers=headers, json={"code": "000000"})
    client.post("/api/v1/auth/password/forgot", json={"identifier": "asha@example.com"})
    reset_token = re.search(r"token=([\w-]+)", messenger.messages[-1].body).group(1)  # type: ignore[union-attr]
    client.post(
        "/api/v1/auth/password/reset", json={"token": reset_token, "new_password": password + "!"}
    )
    client.post(
        "/api/v1/auth/login", json={"identifier": "asha@example.com", "password": "wrong-password"}
    )

    logs = capsys.readouterr().out
    assert '"event": "request"' in logs  # the logs were captured
    for secret in (password, access_token, first_refresh, code, reset_token):
        assert secret not in logs


def test_set_password_signs_the_accounts_out_and_skips_unknown_emails(
    session_factory: sessionmaker[Session], client: TestClient
) -> None:
    """The operator command behind `make demo` (Gate 9c)."""
    create_user(session_factory, email="kavya@example.com")
    client.post(
        "/api/v1/auth/register",
        json={"name": "Rohan", "email": "rohan@example.com", "password": ADMIN_PASSWORD},
    )
    with session_factory() as session:
        count = service.set_password(
            session,
            emails=["Kavya@Example.com", "rohan@example.com", "nobody@example.com"],
            password="a-new-pass-phrase",
        )
    assert count == 2
    assert client.post("/api/v1/auth/refresh").status_code == 401  # signed out
    for email in ("kavya@example.com", "rohan@example.com"):
        signed_in = client.post(
            "/api/v1/auth/login", json={"identifier": email, "password": "a-new-pass-phrase"}
        )
        assert signed_in.status_code == 200
    with session_factory() as session:
        actions = session.execute(select(AuditLog.action)).scalars().all()
        assert actions.count("user.password_set") == 2
        with pytest.raises(AppError):
            service.set_password(session, emails=["kavya@example.com"], password="short")
