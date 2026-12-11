"""The risk rules (spec 8.14), as pure functions: what the Risk module observed in a rule's
window, and the thresholds from `platform_config.risk_rules`, in; a `Hit` (a score from 0 to
100 and the details an admin needs) or None out. The service records what it sees and asks
these. Rules only flag; nothing here suspends anyone (RISK-R1)."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.platform_config import RiskRules

FAILED_QR_SCANS = "RISK_FAILED_QR_SCANS"
DUPLICATE_BOOKING = "RISK_DUPLICATE_BOOKING"
SUSPICIOUS_BOOKING_PATTERN = "RISK_SUSPICIOUS_BOOKING_PATTERN"
PAYMENT_FAILURES = "RISK_PAYMENT_FAILURES"
QR_REPLAY = "RISK_QR_REPLAY"
CANCELLATION_PATTERN = "RISK_CANCELLATION_PATTERN"
HOST_LISTING_ABUSE = "RISK_HOST_LISTING_ABUSE"
REFRESH_TOKEN_REUSE = "RISK_REFRESH_TOKEN_REUSE"  # noqa: S105 - a rule code (D71; hook of D11)

RULE_CODES = (
    FAILED_QR_SCANS,
    DUPLICATE_BOOKING,
    SUSPICIOUS_BOOKING_PATTERN,
    PAYMENT_FAILURES,
    QR_REPLAY,
    CANCELLATION_PATTERN,
    HOST_LISTING_ABUSE,
    REFRESH_TOKEN_REUSE,
)


@dataclass(frozen=True)
class Hit:
    score: int
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime

    def overlaps(self, other: "Window") -> bool:
        return self.start < other.end and other.start < self.end


def _score(base: int, count: int, threshold: int) -> int:
    """`base` at the threshold, 10 more for each step beyond it, at most 100."""
    return min(100, base + 10 * max(0, count - threshold))


def failed_qr_scans(failed: int, rules: RiskRules) -> Hit | None:
    """RISK_FAILED_QR_SCANS: at least `failed_scans` refused scans of one booking's pass, or at
    one scanner, within `failed_scans_minutes`."""
    if failed < rules.failed_scans:
        return None
    return Hit(
        _score(50, failed, rules.failed_scans),
        {"failed_scans": failed, "window_minutes": rules.failed_scans_minutes},
    )


def duplicate_booking(new: Window, earlier: Sequence[Window], rules: RiskRules) -> Hit | None:
    """RISK_DUPLICATE_BOOKING: the same user booking the same listing for the same or an
    overlapping window at least `duplicate_bookings` times within the window. `earlier` are
    the user's other bookings of that listing made in the window."""
    attempts = 1 + sum(1 for window in earlier if window.overlaps(new))
    if attempts < rules.duplicate_bookings:
        return None
    return Hit(
        _score(60, attempts, rules.duplicate_bookings),
        {"attempts": attempts, "window_minutes": rules.duplicate_booking_minutes},
    )


def suspicious_booking_pattern(
    bookings_last_hour: int, short_cancellations: int, rules: RiskRules
) -> Hit | None:
    """RISK_SUSPICIOUS_BOOKING_PATTERN: more than `bookings_per_hour` bookings made in an hour,
    or at least `short_cancellations` very short bookings (at most `short_booking_minutes`
    long) cancelled by the driver within `short_cancellation_hours`."""
    reasons = []
    if bookings_last_hour > rules.bookings_per_hour:
        reasons.append("many_bookings")
    if short_cancellations >= rules.short_cancellations:
        reasons.append("short_bookings_cancelled")
    if not reasons:
        return None
    score = max(
        _score(50, bookings_last_hour, rules.bookings_per_hour + 1)
        if "many_bookings" in reasons
        else 0,
        _score(50, short_cancellations, rules.short_cancellations)
        if "short_bookings_cancelled" in reasons
        else 0,
    )
    return Hit(
        score,
        {
            "reasons": reasons,
            "bookings_last_hour": bookings_last_hour,
            "short_cancellations": short_cancellations,
        },
    )


def payment_failures(failed: int, rules: RiskRules) -> Hit | None:
    """RISK_PAYMENT_FAILURES: at least `payment_failures` failed payments by one user within
    `payment_failure_minutes`."""
    if failed < rules.payment_failures:
        return None
    return Hit(
        _score(50, failed, rules.payment_failures),
        {"failed_payments": failed, "window_minutes": rules.payment_failure_minutes},
    )


def qr_replay(reason: str, booking_status: str | None) -> Hit | None:
    """RISK_QR_REPLAY: a pass presented again after it was used or revoked. A pass used to
    enter and shown again at any gate is refused as ALREADY_CHECKED_IN, so the spec's "same
    pass at two gates within 5 minutes" is caught here too; one that already left belongs to
    a COMPLETED booking."""
    if reason == "QR_REVOKED":
        why = "revoked_pass"
    elif reason == "ALREADY_CHECKED_IN":
        why = "already_inside"
    elif booking_status == "COMPLETED":
        why = "already_left"
    else:
        return None
    return Hit(80, {"why": why, "scan_reason": reason})


def cancellation_pattern(statuses: Sequence[str], rules: RiskRules) -> Hit | None:
    """RISK_CANCELLATION_PATTERN: more than `cancellation_rate_bps` of the user's last
    `cancellation_sample` paid bookings cancelled, once there are `cancellation_minimum`.
    `statuses` are newest first."""
    sample = list(statuses[: rules.cancellation_sample])
    if len(sample) < rules.cancellation_minimum:
        return None
    cancelled = sample.count("CANCELLED")
    if cancelled * 10_000 <= rules.cancellation_rate_bps * len(sample):
        return None
    return Hit(
        min(100, 40 + 60 * cancelled // len(sample)),
        {"cancelled": cancelled, "bookings": len(sample)},
    )


def host_listing_abuse(
    listings_last_day: int,
    similar: Sequence[tuple[str, str, str]],
    rejected: int,
    rules: RiskRules,
) -> Hit | None:
    """RISK_HOST_LISTING_ABUSE: more than `listings_per_day` listings made in 24 hours,
    another host's listing at the same spot or with the same title (`similar`: listing id,
    host id, "location" or "title"), or at least `rejected_listings` listings rejected."""
    reasons = []
    if listings_last_day > rules.listings_per_day:
        reasons.append("many_listings")
    if similar:
        reasons.append("duplicate_listing")
    if rejected >= rules.rejected_listings:
        reasons.append("rejected_listings")
    if not reasons:
        return None
    return Hit(
        min(100, 40 + 20 * len(reasons)),
        {
            "reasons": reasons,
            "listings_last_day": listings_last_day,
            "similar": [
                {"listing_id": listing, "host_id": host, "why": why}
                for listing, host, why in similar
            ],
            "rejected_listings": rejected,
        },
    )


def refresh_token_reuse() -> Hit:
    """A refresh token presented again after it was rotated: someone else may hold it
    (DECISIONS D11). Always flagged."""
    return Hit(90, {"why": "refresh_token_reused"})
