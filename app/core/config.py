"""Application settings, read from environment variables (see .env.example)."""

import base64
import binascii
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
# A valid Fernet key, used only outside production when FIELD_ENCRYPTION_KEY is empty.
# Production refuses it.
DEVELOPMENT_FIELD_ENCRYPTION_KEY = "REMOVED-RETIRED-DEV-SECRET"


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

    # Field encryption (spec 16.3): Fernet keys, comma-separated. The first encrypts; all of
    # them decrypt, so a key can be rotated without rewriting old rows at once.
    field_encryption_key: str = ""

    # Uploads (spec 2.3). Listing photos are public and served at /media; verification
    # documents live in a separate private directory and are never served statically.
    storage_dir: Path = Path("/data/uploads")
    private_storage_dir: Path = Path("/data/private")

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

        if not self.field_encryption_key and not self.is_production:
            self.field_encryption_key = DEVELOPMENT_FIELD_ENCRYPTION_KEY
        keys = self.field_encryption_keys
        if not keys or not all(_is_fernet_key(key) for key in keys):
            raise ValueError(
                "FIELD_ENCRYPTION_KEY must be one or more comma-separated Fernet keys "
                '(python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())")'
            )
        if self.is_production and DEVELOPMENT_FIELD_ENCRYPTION_KEY in keys:
            raise ValueError("FIELD_ENCRYPTION_KEY must not be the development key in production")
        return self

    @property
    def field_encryption_keys(self) -> list[str]:
        return [key.strip() for key in self.field_encryption_key.split(",") if key.strip()]

    @property
    def is_production(self) -> bool:
        return self.env == "production"


def _is_fernet_key(key: str) -> bool:
    """A Fernet key is 32 bytes in URL-safe base64."""
    try:
        return len(base64.urlsafe_b64decode(key.encode())) == 32
    except (ValueError, binascii.Error):
        return False


@lru_cache
def get_settings() -> Settings:
    return Settings()
