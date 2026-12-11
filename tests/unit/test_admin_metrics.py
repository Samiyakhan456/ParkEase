"""Spec 20.3: each MVP success metric from a small fixture of counts. The counts themselves
come from the database; tests/integration/test_admin.py checks them on a fixture dataset."""

from dataclasses import replace
from datetime import UTC, datetime

from app.modules.access.service import ScanCounts
from app.modules.admin.metrics import Counts, rate, summarize
from app.modules.booking.service import DemandCounts
from app.modules.listing.service import SupplyCounts
from app.modules.payment.service import RevenueCounts

START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 11, tzinfo=UTC)

FIXTURE = Counts(
    start=START,
    end=END,
    supply=SupplyCounts(live=4, live_capacity=10, created=5, created_live=2),
    verified_hosts=3,
    searches=120,
    demand=DemandCounts(created=18, confirmed=12, bookers=8, repeat_bookers=3),
    booking_conflicts=2,
    search_to_booking_seconds=[600.0, 60.0, 1800.0, 300.0],
    revenue=RevenueCounts(
        gmv_paise=150_000,
        commission_paise=14_000,
        captured_bookings=12,
        penalty_paise=10_000,
        platform_penalty_paise=2_000,
        payments_settled=16,
        payments_failed=4,
        refunds=3,
        refunded_paise=9_000,
    ),
    scans=ScanCounts(granted=19, failed=1),
    disputes=1,
    risk_flags={"RISK_FAILED_QR_SCANS": 2, "RISK_PAYMENT_FAILURES": 1},
)


def test_rate_is_null_when_there_is_nothing_to_divide_by() -> None:
    assert rate(0, 0).rate is None
    assert rate(1, 3).rate == 0.3333
    assert rate(2, 2).model_dump() == {"count": 2, "of": 2, "rate": 1.0}


def test_period_is_echoed() -> None:
    summary = summarize(FIXTURE).model_dump(by_alias=True)
    assert (summary["from"], summary["to"]) == (START, END)


# ---------- supply ----------


def test_metric_active_listings_and_verified_hosts() -> None:
    supply = summarize(FIXTURE).supply
    assert (supply.active_listings, supply.verified_hosts) == (4, 3)


def test_metric_average_capacity_per_listing() -> None:
    assert summarize(FIXTURE).supply.average_capacity == 2.5
    no_listings = replace(FIXTURE, supply=SupplyCounts(0, 0, 0, 0))
    assert summarize(no_listings).supply.average_capacity is None


def test_metric_listing_activation_rate() -> None:
    assert summarize(FIXTURE).supply.listing_activation.model_dump() == {
        "count": 2,
        "of": 5,
        "rate": 0.4,
    }


# ---------- demand ----------


def test_metric_search_volume() -> None:
    assert summarize(FIXTURE).demand.searches == 120


def test_metric_booking_conversion_counts_conflicts_as_attempts() -> None:
    demand = summarize(FIXTURE).demand
    assert demand.booking_attempts == 20  # 18 bookings made + 2 that found no space
    assert demand.booking_conversion.model_dump() == {"count": 12, "of": 20, "rate": 0.6}


def test_metric_repeat_booking_rate() -> None:
    assert summarize(FIXTURE).demand.repeat_booking.model_dump() == {
        "count": 3,
        "of": 8,
        "rate": 0.375,
    }


def test_metric_search_to_booking_median() -> None:
    demand = summarize(FIXTURE).demand
    assert demand.search_to_booking_median_seconds == 450.0  # median of 60, 300, 600, 1800
    assert demand.search_sessions_measured == 4
    odd = replace(FIXTURE, search_to_booking_seconds=[900.0, 30.0, 120.0])
    assert summarize(odd).demand.search_to_booking_median_seconds == 120.0
    none = replace(FIXTURE, search_to_booking_seconds=[])
    assert summarize(none).demand.search_to_booking_median_seconds is None


# ---------- revenue ----------


def test_metric_gmv_and_commission() -> None:
    revenue = summarize(FIXTURE).revenue
    assert (revenue.gmv_paise, revenue.commission_paise) == (150_000, 14_000)


def test_metric_average_booking_value() -> None:
    assert summarize(FIXTURE).revenue.average_booking_value_paise == 12_500
    nothing = replace(FIXTURE, revenue=replace(FIXTURE.revenue, gmv_paise=0, captured_bookings=0))
    assert summarize(nothing).revenue.average_booking_value_paise is None


def test_metric_revenue_per_listing() -> None:
    assert summarize(FIXTURE).revenue.revenue_per_listing_paise == 37_500
    no_listings = replace(FIXTURE, supply=SupplyCounts(0, 0, 0, 0))
    assert summarize(no_listings).revenue.revenue_per_listing_paise is None


def test_metric_penalty_revenue() -> None:
    revenue = summarize(FIXTURE).revenue
    assert (revenue.penalty_revenue_paise, revenue.platform_penalty_paise) == (10_000, 2_000)


# ---------- trust and reliability ----------


def test_metric_qr_scan_success_rate_and_failed_access() -> None:
    trust = summarize(FIXTURE).trust
    assert trust.qr_scans.model_dump() == {"count": 19, "of": 20, "rate": 0.95}
    assert trust.failed_access_attempts == 1


def test_metric_booking_conflicts() -> None:
    assert summarize(FIXTURE).trust.booking_conflicts == 2


def test_metric_payment_failure_rate() -> None:
    assert summarize(FIXTURE).trust.payment_failure.model_dump() == {
        "count": 4,
        "of": 16,
        "rate": 0.25,
    }


def test_metric_refund_rate() -> None:
    trust = summarize(FIXTURE).trust
    assert trust.refund.model_dump() == {"count": 3, "of": 12, "rate": 0.25}
    assert trust.refunded_paise == 9_000


def test_metric_dispute_rate() -> None:
    assert summarize(FIXTURE).trust.dispute.model_dump() == {"count": 1, "of": 12, "rate": 0.0833}


def test_metric_fraud_attempts() -> None:
    trust = summarize(FIXTURE).trust
    assert trust.risk_flags == 3
    assert trust.risk_flags_by_rule == {"RISK_FAILED_QR_SCANS": 2, "RISK_PAYMENT_FAILURES": 1}


def test_an_empty_period_has_no_rates() -> None:
    empty = Counts(
        start=START,
        end=END,
        supply=SupplyCounts(0, 0, 0, 0),
        verified_hosts=0,
        searches=0,
        demand=DemandCounts(0, 0, 0, 0),
        booking_conflicts=0,
        search_to_booking_seconds=[],
        revenue=RevenueCounts(0, 0, 0, 0, 0, 0, 0, 0, 0),
        scans=ScanCounts(0, 0),
        disputes=0,
        risk_flags={},
    )
    summary = summarize(empty)
    rates = [
        summary.supply.listing_activation,
        summary.demand.booking_conversion,
        summary.demand.repeat_booking,
        summary.trust.qr_scans,
        summary.trust.payment_failure,
        summary.trust.refund,
        summary.trust.dispute,
    ]
    assert all(item.rate is None for item in rates)
