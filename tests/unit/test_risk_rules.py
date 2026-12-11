"""Each risk rule on its own (spec 8.14: "each implemented as a named rule with thresholds in
platform_config.risk_rules and a unit test"), at its default thresholds and at changed ones."""

from datetime import UTC, datetime, timedelta

from app.core.platform_config import RiskRules
from app.modules.risk import rules
from app.modules.risk.rules import Window

DEFAULTS = RiskRules()
NOON = datetime(2026, 12, 10, 12, tzinfo=UTC)


def window(start_hour: float, hours: float = 2) -> Window:
    start = NOON + timedelta(hours=start_hour)
    return Window(start, start + timedelta(hours=hours))


def test_RISK_FAILED_QR_SCANS_from_five_refusals() -> None:
    assert rules.failed_qr_scans(4, DEFAULTS) is None
    hit = rules.failed_qr_scans(5, DEFAULTS)
    assert hit is not None
    assert (hit.score, hit.details) == (50, {"failed_scans": 5, "window_minutes": 10})
    assert rules.failed_qr_scans(12, DEFAULTS).score == 100  # type: ignore[union-attr]
    assert rules.failed_qr_scans(2, RiskRules(failed_scans=2)) is not None


def test_RISK_DUPLICATE_BOOKING_counts_overlapping_windows_only() -> None:
    new = window(0)
    assert rules.duplicate_booking(new, [window(0)], DEFAULTS) is None  # two attempts
    overlapping = [window(0), window(1)]
    hit = rules.duplicate_booking(new, overlapping, DEFAULTS)
    assert hit is not None
    assert hit.details["attempts"] == 3
    touching = [window(2), window(-2)]  # end where the new one starts: no overlap
    assert rules.duplicate_booking(new, touching, DEFAULTS) is None
    assert rules.duplicate_booking(new, [window(1)], RiskRules(duplicate_bookings=2)) is not None


def test_RISK_SUSPICIOUS_BOOKING_PATTERN_many_bookings_or_short_ones_cancelled() -> None:
    assert rules.suspicious_booking_pattern(10, 4, DEFAULTS) is None
    many = rules.suspicious_booking_pattern(11, 0, DEFAULTS)
    assert many is not None
    assert many.details["reasons"] == ["many_bookings"]
    short = rules.suspicious_booking_pattern(1, 5, DEFAULTS)
    assert short is not None
    assert short.details["reasons"] == ["short_bookings_cancelled"]
    both = rules.suspicious_booking_pattern(13, 6, DEFAULTS)
    assert both is not None
    assert both.details["reasons"] == ["many_bookings", "short_bookings_cancelled"]
    assert both.score == 70  # the stronger of the two
    assert rules.suspicious_booking_pattern(4, 0, RiskRules(bookings_per_hour=3)) is not None


def test_RISK_PAYMENT_FAILURES_from_three() -> None:
    assert rules.payment_failures(2, DEFAULTS) is None
    hit = rules.payment_failures(3, DEFAULTS)
    assert hit is not None
    assert hit.details == {"failed_payments": 3, "window_minutes": 30}
    assert rules.payment_failures(1, RiskRules(payment_failures=1)) is not None


def test_RISK_QR_REPLAY_a_used_or_revoked_pass() -> None:
    assert rules.qr_replay("QR_REVOKED", "CANCELLED").details["why"] == "revoked_pass"  # type: ignore[union-attr]
    inside = rules.qr_replay("ALREADY_CHECKED_IN", "CHECKED_IN")
    assert inside is not None
    assert inside.details["why"] == "already_inside"
    left = rules.qr_replay("NOT_CHECKED_IN", "COMPLETED")
    assert left is not None
    assert left.details["why"] == "already_left"
    assert rules.qr_replay("INVALID_ACCESS_WINDOW", "CONFIRMED") is None
    assert rules.qr_replay("NOT_CHECKED_IN", "CONFIRMED") is None  # exit before entering
    assert rules.qr_replay("INVALID_SIGNATURE", None) is None


def test_RISK_CANCELLATION_PATTERN_above_half_of_the_last_ten() -> None:
    assert rules.cancellation_pattern(["CANCELLED"] * 4, DEFAULTS) is None  # fewer than 5
    half = ["CANCELLED", "COMPLETED"] * 5
    assert rules.cancellation_pattern(half, DEFAULTS) is None  # exactly 50%: not above
    hit = rules.cancellation_pattern(["CANCELLED"] * 3 + ["COMPLETED"] * 2, DEFAULTS)
    assert hit is not None
    assert hit.details == {"cancelled": 3, "bookings": 5}
    older_ones_ignored = ["COMPLETED"] * 10 + ["CANCELLED"] * 10
    assert rules.cancellation_pattern(older_ones_ignored, DEFAULTS) is None
    strict = RiskRules(cancellation_rate_bps=1000, cancellation_minimum=2)
    assert rules.cancellation_pattern(["CANCELLED", "COMPLETED"], strict) is not None


def test_RISK_HOST_LISTING_ABUSE_many_duplicate_or_rejected_listings() -> None:
    assert rules.host_listing_abuse(5, [], 2, DEFAULTS) is None
    many = rules.host_listing_abuse(6, [], 0, DEFAULTS)
    assert many is not None
    assert many.details["reasons"] == ["many_listings"]
    duplicate = rules.host_listing_abuse(1, [("l1", "h2", "title")], 0, DEFAULTS)
    assert duplicate is not None
    assert duplicate.details["similar"] == [{"listing_id": "l1", "host_id": "h2", "why": "title"}]
    rejected = rules.host_listing_abuse(0, [], 3, DEFAULTS)
    assert rejected is not None
    assert rejected.details["reasons"] == ["rejected_listings"]
    every = rules.host_listing_abuse(9, [("l1", "h2", "location")], 4, DEFAULTS)
    assert every is not None
    assert every.score == 100
    assert rules.host_listing_abuse(0, [], 1, RiskRules(rejected_listings=1)) is not None


def test_RISK_REFRESH_TOKEN_REUSE_is_always_flagged() -> None:
    assert rules.refresh_token_reuse().score == 90


def test_risk_thresholds_come_from_platform_config_with_defaults_for_the_rest() -> None:
    partial = RiskRules.model_validate({"payment_failures": 2})
    assert (partial.payment_failures, partial.failed_scans) == (2, 5)
    assert set(rules.RULE_CODES) >= {
        "RISK_FAILED_QR_SCANS",
        "RISK_DUPLICATE_BOOKING",
        "RISK_SUSPICIOUS_BOOKING_PATTERN",
        "RISK_PAYMENT_FAILURES",
        "RISK_QR_REPLAY",
        "RISK_CANCELLATION_PATTERN",
        "RISK_HOST_LISTING_ABUSE",
    }
