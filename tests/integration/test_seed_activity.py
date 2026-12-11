"""The seeded activity (spec 21.1, Gate 9c): demo accounts, every booking status, reviews,
disputes and risk flags, all made by the real services, once."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core import clock
from app.core.config import Settings
from scripts import seed as seed_script
from scripts.seed import seed
from scripts.seed_activity import (
    DEMO_ADMIN_EMAIL,
    DEMO_DRIVER_EMAIL,
    DEMO_HOST_EMAIL,
    DEMO_LISTING_ID,
    ActivityReport,
    seed_activity,
)

NOW = datetime.now(UTC).replace(microsecond=0)


def rows(engine: Engine, sql: str, **params: object) -> list[tuple[object, ...]]:
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql), params).all()]


def value(engine: Engine, sql: str, **params: object) -> object:
    with engine.connect() as connection:
        return connection.scalar(text(sql), params)


@pytest.fixture
def seeded(
    engine: Engine, settings: Settings, session_factory: sessionmaker[Session]
) -> ActivityReport:
    seed(engine, settings, hosts=3, listings=120)
    return seed_activity(engine, settings, now=NOW, days=8, drivers=20, per_day=(6, 8))


def test_the_seed_makes_bookings_in_every_status_through_the_services(
    engine: Engine, seeded: ActivityReport
) -> None:
    statuses = dict(rows(engine, "SELECT status, count(*) FROM bookings GROUP BY status"))
    assert set(statuses) == {
        "PENDING",
        "CONFIRMED",
        "CHECKED_IN",
        "COMPLETED",
        "CANCELLED",
        "EXPIRED",
        "FAILED",
    }
    assert seeded.seeded and seeded.bookings == statuses
    # Paid and used bookings have a captured payment; every late exit has its late fee.
    assert not rows(
        engine,
        "SELECT b.id FROM bookings b WHERE b.status IN ('CONFIRMED', 'CHECKED_IN', 'COMPLETED') "
        "AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.booking_id = b.id "
        "AND p.payment_type = 'BOOKING' "
        "AND p.status IN ('CAPTURED', 'PARTIALLY_REFUNDED', 'REFUNDED'))",
    )
    late = value(engine, "SELECT count(*) FROM bookings WHERE late_fee_paise > 0")
    assert late and late == value(
        engine, "SELECT count(*) FROM payments WHERE payment_type = 'PENALTY'"
    )
    # Money moved only through the ledger: each captured booking payment has its entries.
    assert not rows(
        engine,
        "SELECT p.id FROM payments p WHERE p.payment_type = 'BOOKING' AND p.status = 'CAPTURED' "
        "AND NOT EXISTS (SELECT 1 FROM ledger_entries l WHERE l.payment_id = p.id)",
    )
    # Entries and exits were scanned at a gate (access logs), and the passes were issued.
    assert value(engine, "SELECT count(*) FROM entry_logs WHERE success AND action = 'EXIT'")
    assert value(engine, "SELECT count(*) FROM qr_credentials")


def test_the_seed_adds_reviews_disputes_flags_and_payouts(
    engine: Engine, seeded: ActivityReport
) -> None:
    assert seeded.reviews > 0
    assert seeded.disputes == {"OPEN": 1, "RESOLVED": 1, "UNDER_REVIEW": 1}
    rules = {row[0] for row in rows(engine, "SELECT rule_code FROM risk_flags")}
    assert {"RISK_DUPLICATE_BOOKING", "RISK_PAYMENT_FAILURES", "RISK_FAILED_QR_SCANS"} <= rules
    assert value(engine, "SELECT count(*) FROM review_reports WHERE status = 'OPEN'") == 1
    assert seeded.payouts > 0
    weeks = value(engine, "SELECT count(*) FROM job_runs WHERE job = 'earnings.weekly_payouts'")
    assert weeks  # the worker will not pay the same week again when it starts
    # The settled dispute refunded half the booking.
    refund = rows(
        engine,
        "SELECT d.refund_paise, b.amount_paise FROM disputes d JOIN bookings b "
        "ON b.id = d.booking_id WHERE d.status = 'RESOLVED'",
    )
    assert refund and refund[0][0] == refund[0][1] // 2


def test_demo_accounts_and_the_demo_gate(engine: Engine, seeded: ActivityReport) -> None:
    accounts = dict(
        rows(
            engine,
            "SELECT u.email, string_agg(r.role, ',' ORDER BY r.role) FROM users u "
            "JOIN user_roles r ON r.user_id = u.id WHERE u.email LIKE 'demo.%' GROUP BY u.email",
        )
    )
    assert accounts == {
        DEMO_ADMIN_EMAIL: "ADMIN",
        DEMO_HOST_EMAIL: "DRIVER,HOST",
        DEMO_DRIVER_EMAIL: "DRIVER",
    }
    assert seeded.scanner_key and seeded.scanner_key.startswith("pek_")
    gate = rows(
        engine,
        "SELECT g.name, count(d.id) FROM gates g JOIN scanner_devices d ON d.gate_id = g.id "
        "WHERE g.spot_id = :spot GROUP BY g.name",
        spot=DEMO_LISTING_ID,
    )
    assert gate == [("Main gate", 1)]
    assert value(
        engine, "SELECT count(*) FROM bookings WHERE spot_id = :spot", spot=DEMO_LISTING_ID
    )


def test_the_history_sends_no_messages_and_leaves_the_clock_running(
    engine: Engine, seeded: ActivityReport
) -> None:
    assert value(engine, "SELECT count(*) FROM notifications") == 0
    assert abs(clock.now() - datetime.now(UTC)) < timedelta(seconds=5)
    assert not value(
        engine,
        "SELECT count(*) FROM outbox_events WHERE available_at <= now() AND status = 'PENDING'",
    )


def test_a_second_run_adds_nothing(
    engine: Engine, settings: Settings, seeded: ActivityReport
) -> None:
    again = seed_activity(engine, settings, now=NOW, days=8, drivers=20, per_day=(6, 8))
    assert not again.seeded and again.scanner_key is None
    assert again.bookings == seeded.bookings and again.reviews == seeded.reviews


def test_the_seed_command_line_prints_the_scanner_key_once(
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clean_db: None,
) -> None:
    monkeypatch.setattr(seed_script, "get_settings", lambda: settings)
    seed_script.main(["--hosts", "2", "--listings", "40", "--days", "3", "--drivers", "12"])
    first = capsys.readouterr().out
    assert "Scanner key for the demo gate" in first
    assert "In the database:" in first
    seed_script.main(["--hosts", "2", "--listings", "40", "--days", "3", "--drivers", "12"])
    second = capsys.readouterr().out
    assert "Scanner key" not in second
    assert "already seeded" in second
