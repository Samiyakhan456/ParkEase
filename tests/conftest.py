"""Shared fixtures. Tests run against the real PostgreSQL/PostGIS, Redis and Mailpit from
docker-compose (`make services`), never SQLite or mocks (spec section 18)."""

# First, before anything imports the app (app/main.py builds it at import time): the required
# secrets, as fixed test-only values put into os.environ (DECISIONS D89).
from tests.fixed_secrets import TEST_ENVIRONMENT

# isort: split

import os
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import uvicorn
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core import clock
from app.core.config import Settings
from app.core.db import Base, make_engine, make_session_factory
from app.core.messaging import OutgoingMessage, provider_unavailable
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://parkease:parkease@localhost:5432/parkease_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")
TEST_SMTP_HOST = os.environ.get("TEST_SMTP_HOST", "localhost")
TEST_MAILPIT_API = os.environ.get("TEST_MAILPIT_API", "http://localhost:8025")
# Nothing listens on these: used to test how the app behaves when a dependency is down.
UNREACHABLE_DATABASE_URL = "postgresql+psycopg://parkease:parkease@127.0.0.1:5499/parkease"
UNREACHABLE_REDIS_URL = "redis://127.0.0.1:6399/0"
FROZEN_AT = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
# Upload directories for apps built with make_settings() alone; the `settings` fixture gives
# each test its own.
_SHARED_STORAGE = Path(tempfile.mkdtemp(prefix="parkease-tests-"))


def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


@pytest.fixture(scope="session")
def database_url() -> str:
    """The test database, created if missing and migrated to head once per session."""
    url = make_url(TEST_DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        exists = connection.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database}
        ).scalar()
        if not exists:
            connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    command.upgrade(alembic_config(TEST_DATABASE_URL), "head")
    return TEST_DATABASE_URL


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        # The fixed test-only secrets, named explicitly so a test that changes os.environ
        # still gets them; a test may override any of them.
        **{name.lower(): value for name, value in TEST_ENVIRONMENT.items()},
        "env": "test",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "metrics_token": "",
        "smtp_host": TEST_SMTP_HOST,
        "public_base_url": "http://parkease.test",
        "storage_dir": _SHARED_STORAGE / "uploads",
        "private_storage_dir": _SHARED_STORAGE / "private",
        "geocoder": "none",  # tests never call OpenStreetMap; they install a fake
        "worker_metrics_port": 0,  # a test that wants the worker's /metrics picks a free port
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return make_settings(
        database_url=database_url,
        storage_dir=tmp_path / "uploads",
        private_storage_dir=tmp_path / "private",
    )


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = make_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def clean_db(engine: Engine) -> None:
    """Empty every application table before the test (TRUNCATE is not blocked by the
    append-only triggers, which guard UPDATE and DELETE)."""
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def session_factory(engine: Engine, clean_db: None) -> sessionmaker[Session]:
    return make_session_factory(engine)


@pytest.fixture
def redis_client() -> Iterator[Redis]:
    """The test Redis database, emptied before the test."""
    client = Redis.from_url(TEST_REDIS_URL)
    client.flushdb()
    yield client
    client.close()


class RecordingMessenger:
    """Captures outgoing messages instead of sending them."""

    def __init__(self) -> None:
        self.messages: list[OutgoingMessage] = []
        self.fail = False

    def send(self, message: OutgoingMessage) -> None:
        if self.fail:
            raise provider_unavailable()
        self.messages.append(message)


@pytest.fixture
def messenger() -> RecordingMessenger:
    return RecordingMessenger()


@pytest.fixture
def app(
    settings: Settings, clean_db: None, redis_client: Redis, messenger: RecordingMessenger
) -> FastAPI:
    app = create_app(settings)
    app.state.messenger = messenger
    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def server(app: FastAPI) -> Iterator[str]:
    """The app on a real HTTP server in this process (it shares the frozen clock): for tests
    that need parallel requests or the mock gateway's webhooks over HTTP."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    uvicorn_server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", access_log=False, backlog=256)
    )
    thread = threading.Thread(target=uvicorn_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not uvicorn_server.started:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/api/v1"
    uvicorn_server.should_exit = True
    thread.join(timeout=15)
    sock.close()


@pytest.fixture
def frozen_clock() -> Iterator[datetime]:
    clock.freeze(FROZEN_AT)
    yield FROZEN_AT
    clock.unfreeze()
