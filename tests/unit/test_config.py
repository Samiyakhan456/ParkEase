"""Settings come from the environment, with safe defaults."""

import json
import re
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.core.config import (
    DEVELOPMENT_JWT_SECRET,
    DEVELOPMENT_MOCK_WEBHOOK_SECRET,
    DEVELOPMENT_QR_SECRET,
    Settings,
)

STRONG_SECRET = "s3cret-" * 6
FIELD_KEY = Fernet.generate_key().decode()


def test_settings_read_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("JWT_ACCESS_MINUTES", "5")
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", FIELD_KEY)
    monkeypatch.setenv("STORAGE_DIR", "/srv/media")
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", STRONG_SECRET)
    monkeypatch.setenv("PAYMENT_POLICY", "authorize_then_capture")
    monkeypatch.setenv("QR_SECRETS", json.dumps({"k1": STRONG_SECRET, "k2": STRONG_SECRET + "2"}))
    monkeypatch.setenv("QR_ACTIVE_KID", "k2")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.is_production
    assert settings.qr_secret_map == {"k1": STRONG_SECRET, "k2": STRONG_SECRET + "2"}
    assert settings.qr_active_kid == "k2"
    assert settings.mock_webhook_secret == STRONG_SECRET
    assert settings.payment_policy == "authorize_then_capture"
    assert not settings.mock_gateway_enabled  # never in production (spec 11.2)
    assert settings.database_url.endswith("@db:5432/x")
    assert settings.redis_url == ""
    assert settings.jwt_secret == STRONG_SECRET
    assert settings.jwt_access_minutes == 5
    assert settings.field_encryption_keys == [FIELD_KEY]
    assert str(settings.storage_dir) == "/srv/media"


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    with pytest.raises(ValueError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_development_without_jwt_secret_uses_the_development_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("JWT_SECRET", "")
    assert Settings(_env_file=None).jwt_secret == DEVELOPMENT_JWT_SECRET  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "secret",
    ["", "short", "change-me" * 5, DEVELOPMENT_JWT_SECRET],
    ids=["empty", "short", "placeholder", "dev-secret"],
)
def test_production_refuses_a_weak_jwt_secret(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "secret",
    ["", "short", "change-me" * 5, DEVELOPMENT_MOCK_WEBHOOK_SECRET],
    ids=["empty", "short", "placeholder", "dev-secret"],
)
def test_production_refuses_a_weak_webhook_secret_PAY_R1(
    monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", FIELD_KEY)
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", secret)
    with pytest.raises(ValueError, match="MOCK_WEBHOOK_SECRET"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_development_gets_the_development_webhook_secret_and_the_mock_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", "")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.mock_webhook_secret == DEVELOPMENT_MOCK_WEBHOOK_SECRET
    assert settings.payment_policy == "capture_on_success"  # spec 8.6 BOOK-R4 default
    assert settings.mock_gateway_enabled


@pytest.mark.parametrize(
    ("secrets", "active"),
    [
        ("", "k1"),
        (json.dumps({"k1": "short"}), "k1"),
        (json.dumps({"k1": "change-me" * 5}), "k1"),
        (json.dumps({"k1": DEVELOPMENT_QR_SECRET}), "k1"),
        (json.dumps({"k1": STRONG_SECRET}), "k2"),
        (json.dumps({"bad kid!": STRONG_SECRET}), "bad kid!"),
        ("not json", "k1"),
        (json.dumps(["k1", STRONG_SECRET]), "k1"),
    ],
    ids=[
        "empty",
        "short",
        "placeholder",
        "dev-secret",
        "active-kid-missing",
        "bad-kid",
        "not-json",
        "not-an-object",
    ],
)
def test_production_refuses_weak_or_malformed_qr_secrets_QR_R3(
    monkeypatch: pytest.MonkeyPatch, secrets: str, active: str
) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", FIELD_KEY)
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", STRONG_SECRET)
    monkeypatch.setenv("QR_SECRETS", secrets)
    monkeypatch.setenv("QR_ACTIVE_KID", active)
    with pytest.raises(ValueError, match="QR_SECRETS"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_development_gets_a_development_qr_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("QR_SECRETS", "")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.qr_secret_map == {"k1": DEVELOPMENT_QR_SECRET}


def test_example_env_file_has_no_comment_after_an_empty_value_D80() -> None:
    """Docker Compose reads `KEY=   # note` as the value "# note"; pydantic-settings reads it as
    empty. Found at Gate 8b: METRICS_TOKEN became the comment and Prometheus got 401."""
    example = Path(__file__).resolve().parents[2] / ".env.example"
    bad = [line for line in example.read_text().splitlines() if re.match(r"^[A-Z0-9_]+=\s+#", line)]
    assert bad == []
