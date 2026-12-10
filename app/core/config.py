"""Application settings, read from environment variables (see .env.example)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Used only outside production when JWT_SECRET is empty, so a fresh clone runs without setup.
# Production refuses it (and any secret shorter than 32 characters).
DEVELOPMENT_JWT_SECRET = "REMOVED-RETIRED-DEV-SECRET"  # noqa: S105
MIN_PRODUCTION_SECRET_LENGTH = 32


class Settings(BaseSettings):
    """Process configuration. Business policy that changes at runtime lives in
    `platform_config` instead (from a later gate)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = "postgresql+psycopg://parkease:parkease@localhost:5432/parkease"
    # Optional: empty runs without Redis (caches bypassed, /readyz reports "degraded").
    redis_url: str = ""
    frontend_dir: Path = PROJECT_ROOT / "frontend"
    # When set, GET /metrics requires "Authorization: Bearer <token>". In production without a
    # token, /metrics is not served at all.
    metrics_token: str = ""
    worker_poll_seconds: float = 2.0
    outbox_max_attempts: int = 10

    # Identity (spec 2.3: access token 15 minutes, refresh token 7 days).
    jwt_secret: str = ""
    jwt_access_minutes: int = 15
    jwt_refresh_days: int = 7
    # Base URL of the site, used in links sent by email/SMS (password reset).
    public_base_url: str = "http://localhost:8000"

    # Outgoing messages. In development both email and SMS land in Mailpit (DECISIONS D12).
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    mail_from: str = "ParkEase <no-reply@parkease.local>"
    sms_provider: Literal["mailpit"] = "mailpit"

    @model_validator(mode="after")
    def _check_secrets(self) -> Self:
        if self.env == "production":
            if (
                len(self.jwt_secret) < MIN_PRODUCTION_SECRET_LENGTH
                or "change-me" in self.jwt_secret
                or self.jwt_secret == DEVELOPMENT_JWT_SECRET
            ):
                raise ValueError(
                    "JWT_SECRET must be set to a random value of at least "
                    f"{MIN_PRODUCTION_SECRET_LENGTH} characters in production"
                )
        elif not self.jwt_secret:
            self.jwt_secret = DEVELOPMENT_JWT_SECRET
        return self

    @property
    def is_production(self) -> bool:
        return self.env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
