"""`make demo` (Gate 9c, docs/DEMO.md): run after `make seed`.

1. Asks for one password (hidden as it is typed, asked twice) and sets it on the three demo
   accounts: demo.admin@parkease.test, demo.host@parkease.test and demo.driver@parkease.test.
   It is written nowhere else (DECISIONS D85).
2. Makes sure the demo driver's car is parked past the end of its booking at the demo listing,
   so the guard's exit scan shows a late fee. The booking is made, paid for and let in (by the
   demo host, by hand, with a reason) through the services, with the clock set back three hours.
   Skipped when the demo driver is already parked there.

The worker must not run meanwhile (`make demo` stops and restarts it), as for `make seed`.
"""

import argparse
import getpass
import os
import sys
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, text

from app.core import clock
from app.core.audit import RequestMeta
from app.core.auth import Role
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import AppError
from app.modules.access import service as access_service
from app.modules.access.schemas import OverrideRequest
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import PASSWORD_MIN_LENGTH
from scripts.seed_activity import (
    DEMO_DRIVER_ID,
    DEMO_EMAILS,
    DEMO_GATE,
    DEMO_HOST_USER_ID,
    DEMO_LISTING_ID,
    Replay,
    Story,
    demo_pool_listing,
)

DEMO_META = RequestMeta(request_id="make-demo")
OVERRIDE_REASON = "The driver's phone was flat, so the guard checked the booking by hand."


def parked_booking(engine: Engine) -> uuid.UUID | None:
    """The demo driver's booking currently parked at the demo listing, if any."""
    with engine.connect() as connection:
        found = connection.scalar(
            text(
                "SELECT id FROM bookings WHERE user_id = :driver AND spot_id = :listing "
                "AND status = 'CHECKED_IN' ORDER BY start_time DESC LIMIT 1"
            ),
            {"driver": DEMO_DRIVER_ID, "listing": DEMO_LISTING_ID},
        )
    return found if isinstance(found, uuid.UUID) else None


def _demo_gate(engine: Engine) -> uuid.UUID | None:
    with engine.connect() as connection:
        found = connection.scalar(
            text("SELECT id FROM gates WHERE spot_id = :listing AND name = :name"),
            {"listing": DEMO_LISTING_ID, "name": DEMO_GATE},
        )
    return found if isinstance(found, uuid.UUID) else None


def park_overstayed(engine: Engine, settings: Settings, now: datetime) -> uuid.UUID:
    """Book 2 h 10 min that ended 40 minutes ago, pay, and let the car in by hand."""
    replay = Replay(engine, settings, None)
    start = now - timedelta(hours=2, minutes=50)
    story = Story(
        DEMO_DRIVER_ID,
        demo_pool_listing(),
        now - timedelta(hours=3),
        start,
        now - timedelta(minutes=40),
        "parked",
    )
    gate = _demo_gate(engine)
    try:
        replay.at(story.created_at)
        replay.book(story)
        if story.booking_id is None:
            refused = ", ".join(replay.outcomes) or "unknown reason"
            raise SystemExit(f"The demo booking was refused ({refused}).")
        replay.drain()
        replay.at(story.created_at + timedelta(minutes=2))
        replay.pay(story)
        replay.drain()
        replay.at(start + timedelta(minutes=5))
        with replay.sessions() as session:
            access_service.override(
                session,
                replay.principal(DEMO_HOST_USER_ID, Role.HOST),
                OverrideRequest(
                    booking_id=story.booking_id,
                    action="OVERRIDE_ENTRY",
                    reason=OVERRIDE_REASON,
                    gate_id=gate,
                ),
                DEMO_META,
            )
        replay.drain()
    finally:
        clock.unfreeze()
    return story.booking_id


def ask_password(prompt: Callable[[str], str]) -> str | None:
    password = prompt(
        f"Password for the three demo accounts (at least {PASSWORD_MIN_LENGTH} characters): "
    )
    if len(password) < PASSWORD_MIN_LENGTH:
        print(f"The password needs at least {PASSWORD_MIN_LENGTH} characters.", file=sys.stderr)
        return None
    if prompt("Repeat the password: ") != password:
        print("The passwords do not match.", file=sys.stderr)
        return None
    return password


def run(
    settings: Settings,
    *,
    prompt: Callable[[str], str] = getpass.getpass,
    now: datetime | None = None,
) -> int:
    engine = make_engine(settings.database_url)
    try:
        if _demo_gate(engine) is None:
            print("No demo data yet: run `make seed` first.", file=sys.stderr)
            return 1
        password = ask_password(prompt)
        if password is None:
            return 1
        with make_session_factory(engine)() as session:
            try:
                count = identity_service.set_password(
                    session, emails=DEMO_EMAILS, password=password
                )
            except AppError as exc:
                print(exc.message, file=sys.stderr)
                return 1
        if count != len(DEMO_EMAILS):
            print("Some demo accounts are missing: run `make seed` first.", file=sys.stderr)
            return 1
        moment = (now or datetime.now(UTC)).replace(microsecond=0)
        if parked_booking(engine) is None:
            park_overstayed(engine, settings, moment)
            parked = "parked now, 40 minutes past the end of the booking (made just now)"
        else:
            parked = "still parked from an earlier `make demo`"
    finally:
        engine.dispose()
    base = settings.public_base_url.rstrip("/")
    print(
        "\n".join(
            (
                "The demo is ready. Sign in with the password you typed:",
                f"  Driver  {DEMO_EMAILS[2]}  {base}/login.html",
                f"  Host    {DEMO_EMAILS[1]}",
                f"  Admin   {DEMO_EMAILS[0]}",
                f"The demo driver's car is {parked} at the demo listing.",
                "Scan it out at the gate to see the late fee; to see a late fee that cannot be",
                "charged (the gate still opens), restart with MOCK_PENALTY_FAIL=true make up.",
                "The step-by-step script is docs/DEMO.md.",
            )
        )
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.demo",
        description="Set the demo password and park the demo driver's car past its booking.",
    )
    parser.add_argument(
        "--password-from-env",
        action="store_true",
        help="read the password from DEMO_PASSWORD instead of asking (a deployment's start "
        "script, where nobody can type it; D91)",
    )
    args = parser.parse_args(argv)
    if args.password_from_env:
        password = os.environ.get("DEMO_PASSWORD", "")
        return run(get_settings(), prompt=lambda _question: password)
    return run(get_settings())


if __name__ == "__main__":
    sys.exit(main())
