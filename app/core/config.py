"""Application settings, read from environment variables (see .env.example)."""

import base64
import binascii
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Used only outside production when JWT_SECRET is empty, so a fresh clone runs without setup.
# Production refuses it (and any secret shorter than 32 characters).
DEVELOPMENT_JWT_SECRET = "REMOVED-RETIRED-DEV-SECRET"  # noqa: S105
MIN_PRODUCTION_SECRET_LENGTH = 32
# A valid Fernet key, used only outside production when FIELD_ENCRYPTION_KEY is empty.
# Production refuses it.
DEVELOPMENT_FIELD_ENCRYPTION_KEY = "REMOVED-RETIRED-DEV-SECRET"
# Signs the mock payment provider's webhooks outside production when MOCK_WEBHOOK_SECRET is
# empty. Production refuses it.
DEVELOPMENT_MOCK_WEBHOOK_SECRET = "REMOVED-RETIRED-DEV-SECRET"  # noqa: S105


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
    # How often the worker expires lapsed booking holds (requests ignore them anyway).
    hold_expiry_interval_seconds: float = Field(30.0, gt=0)
    outbox_max_attempts: int = 10
    # Payments (spec 11.3/11.4): how often the worker pays out requested refunds, and how
    # often it reconciles captured payments whose booking was not confirmed.
    refund_interval_seconds: float = Field(10.0, gt=0)
    payment_reconcile_interval_seconds: float = Field(60.0, gt=0)

    # Payments (spec 11). Only the mock provider exists (DECISIONS D46); its webhooks are
    # signed with MOCK_WEBHOOK_SECRET. Under capture_on_success a booking is confirmed when
    # the payment is captured; under authorize_then_capture, when it is authorized (BOOK-R4).
    payment_provider: Literal["mock"] = "mock"
    payment_policy: Literal["capture_on_success", "authorize_then_capture"] = "capture_on_success"
    mock_webhook_secret: str = ""
    mock_penalty_fail: bool = False  # the mock refuses saved-method charges (penalties, Gate 7)
    # Where the API reaches itself: the mock gateway posts its signed webhooks here.
    internal_api_url: str = "http://127.0.0.1:8000"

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

    # Search (spec 2.3, 8.4). Radii in metres; bounding boxes in degrees per side.
    search_default_radius_m: int = Field(1000, ge=50)
    search_max_radius_m: int = Field(20_000, ge=50)
    search_max_bbox_degrees: float = Field(1.0, gt=0, le=10)
    nearby_cache_ttl_seconds: int = Field(60, ge=30, le=120)
    # Per client IP (DECISIONS D27). Raise it for load tests run from one machine.
    search_requests_per_minute: int = Field(120, ge=1)
    # Where the map opens (GET /api/v1/config/public).
    map_center_lat: float = Field(19.0760, ge=-90, le=90)
    map_center_lng: float = Field(72.8777, ge=-180, le=180)
    map_zoom: int = Field(13, ge=3, le=18)
    # Where `make seed` places its listings (spec 21.1; Appendix A).
    seed_center_lat: float = Field(19.0760, ge=-90, le=90)
    seed_center_lng: float = Field(72.8777, ge=-180, le=180)

    # Place search (DECISIONS D28): OpenStreetMap Nominatim behind an interface, or "none".
    # Nominatim's usage policy asks for an identifying User-Agent; add a contact in production.
    geocoder: Literal["nominatim", "none"] = "nominatim"
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    geocoder_user_agent: str = "ParkEase/0.3 (development build)"
    geocoder_country_codes: str = "in"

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
        if self.is_production:
            if (
                len(self.mock_webhook_secret) < MIN_PRODUCTION_SECRET_LENGTH
                or "change-me" in self.mock_webhook_secret
                or self.mock_webhook_secret == DEVELOPMENT_MOCK_WEBHOOK_SECRET
            ):
                raise ValueError(
                    "MOCK_WEBHOOK_SECRET must be set to a random value of at least "
                    f"{MIN_PRODUCTION_SECRET_LENGTH} characters in production"
                )
        elif not self.mock_webhook_secret:
            self.mock_webhook_secret = DEVELOPMENT_MOCK_WEBHOOK_SECRET
        if self.search_default_radius_m > self.search_max_radius_m:
            raise ValueError("SEARCH_DEFAULT_RADIUS_M must not exceed SEARCH_MAX_RADIUS_M")
        return self

    @property
    def field_encryption_keys(self) -> list[str]:
        return [key.strip() for key in self.field_encryption_key.split(",") if key.strip()]

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def mock_gateway_enabled(self) -> bool:
        """The dev-only mock gateway endpoints (spec 11.2)."""
        return not self.is_production and self.payment_provider == "mock"


def _is_fernet_key(key: str) -> bool:
    """A Fernet key is 32 bytes in URL-safe base64."""
    try:
        return len(base64.urlsafe_b64decode(key.encode())) == 32
    except (ValueError, binascii.Error):
        return False


@lru_cache
def get_settings() -> Settings:
    return Settings()
