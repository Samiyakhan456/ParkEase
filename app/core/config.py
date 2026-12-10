"""Application settings, read from environment variables (see .env.example)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Process configuration. Business policy that changes at runtime lives in
    `platform_config` instead (from Gate 1)."""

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

    @property
    def is_production(self) -> bool:
        return self.env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
