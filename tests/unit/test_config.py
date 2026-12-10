"""Settings come from the environment, with safe defaults."""

import pytest

from app.core.config import DEVELOPMENT_JWT_SECRET, Settings

STRONG_SECRET = "s3cret-" * 6


def test_settings_read_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("JWT_ACCESS_MINUTES", "5")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.is_production
    assert settings.database_url.endswith("@db:5432/x")
    assert settings.redis_url == ""
    assert settings.jwt_secret == STRONG_SECRET
    assert settings.jwt_access_minutes == 5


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
