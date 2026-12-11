"""`make demo` (Gate 9c, docs/DEMO.md): the typed password on the three demo accounts, and the
demo driver's car parked past its booking, ready for a late exit at the demo gate."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.access import service as access_service
from app.modules.access.schemas import ScanRequest
from scripts import demo
from scripts.seed import seed
from scripts.seed_activity import (
    DEMO_DRIVER_ID,
    DEMO_EMAILS,
    DEMO_LISTING_ID,
    ActivityReport,
    Replay,
    seed_activity,
)

PASSWORD = "demo-pass-phrase-1"


def answers(*values: str) -> Callable[[str], str]:
    queue = iter(values)
    return lambda _: next(queue)


@pytest.fixture
def seeded(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> ActivityReport:
    seed(engine, settings, hosts=2, listings=40)
    return seed_activity(engine, settings, days=3, drivers=12, per_day=(3, 4))


def password_hashes(engine: Engine) -> dict[str, str]:
    with engine.connect() as connection:
        return {
            email: password_hash
            for email, password_hash in connection.execute(
                text("SELECT email, password_hash FROM users WHERE email = ANY(:emails)"),
                {"emails": list(DEMO_EMAILS)},
            ).all()
        }


def parked(engine: Engine) -> list[tuple[uuid.UUID, datetime]]:
    with engine.connect() as connection:
        return [
            (row[0], row[1])
            for row in connection.execute(
                text(
                    "SELECT id, end_time FROM bookings WHERE user_id = :driver "
                    "AND spot_id = :listing AND status = 'CHECKED_IN'"
                ),
                {"driver": DEMO_DRIVER_ID, "listing": DEMO_LISTING_ID},
            ).all()
        ]


def test_make_demo_lets_the_three_demo_accounts_sign_in(
    seeded: ActivityReport,
    settings: Settings,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for email in DEMO_EMAILS:  # the seed leaves them without a usable password
        refused = client.post(
            "/api/v1/auth/login", json={"identifier": email, "password": PASSWORD}
        )
        assert refused.status_code == 401
    assert demo.run(settings, prompt=answers(PASSWORD, PASSWORD)) == 0
    for email in DEMO_EMAILS:
        signed_in = client.post(
            "/api/v1/auth/login", json={"identifier": email, "password": PASSWORD}
        )
        assert signed_in.status_code == 200, email
    out = capsys.readouterr().out
    assert "The demo is ready" in out and PASSWORD not in out


def test_make_demo_parks_the_demo_car_past_its_booking_and_the_exit_scan_charges_late(
    seeded: ActivityReport, engine: Engine, settings: Settings
) -> None:
    assert demo.run(settings, prompt=answers(PASSWORD, PASSWORD)) == 0
    [(booking_id, end_time)] = parked(engine)
    assert end_time < datetime.now(UTC)
    with engine.connect() as connection:
        reason = connection.scalar(
            text("SELECT override_reason FROM entry_logs WHERE booking_id = :id"),
            {"id": booking_id},
        )
    assert reason == demo.OVERRIDE_REASON
    # The guard scans the driver's pass on the way out: the gate opens and a late fee is owed.
    assert seeded.scanner_key is not None
    keys = access_service.QrKeys.from_settings(settings)
    replay = Replay(engine, settings, None)
    driver = replay.principal(DEMO_DRIVER_ID)
    with replay.sessions() as session:
        token = access_service.get_pass(session, driver, booking_id, keys).token
        scanner = access_service.device_for_key(session, seeded.scanner_key)
        assert scanner is not None
        result = access_service.scan(
            session,
            scanner,
            ScanRequest(token=token, action="EXIT", request_id=uuid.uuid4()),
            keys,
            demo.DEMO_META,
        )
    assert result.access_granted
    assert result.late is not None and result.late.fee_paise > 0


def test_running_make_demo_again_keeps_the_parked_car(
    seeded: ActivityReport, engine: Engine, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert demo.run(settings, prompt=answers(PASSWORD, PASSWORD)) == 0
    first = parked(engine)
    assert demo.run(settings, prompt=answers(PASSWORD + "2", PASSWORD + "2")) == 0
    assert parked(engine) == first
    assert "still parked from an earlier `make demo`" in capsys.readouterr().out


@pytest.mark.parametrize("typed", [("short", "short"), (PASSWORD, PASSWORD + "x")])
def test_make_demo_refuses_a_short_or_mistyped_password(
    seeded: ActivityReport,
    engine: Engine,
    settings: Settings,
    typed: tuple[str, str],
) -> None:
    before = password_hashes(engine)
    assert demo.run(settings, prompt=answers(*typed)) == 1
    assert password_hashes(engine) == before
    assert parked(engine) == []


def test_make_demo_asks_for_the_seed_first(
    settings: Settings, clean_db: None, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_prompt(_: str) -> str:
        raise AssertionError("must not ask for a password")

    assert demo.run(settings, prompt=no_prompt) == 1
    assert "make seed" in capsys.readouterr().err
