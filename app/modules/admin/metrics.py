"""The MVP success metrics (spec 20.3) from the counts each module gives: a pure function, so
each rate and average is tested on its own (tests/unit/test_admin_metrics.py)."""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from app.modules.access.service import ScanCounts
from app.modules.admin.schemas import Demand, MetricsSummary, Rate, Revenue, Supply, Trust
from app.modules.booking.service import DemandCounts
from app.modules.listing.service import SupplyCounts
from app.modules.payment.service import RevenueCounts


@dataclass(frozen=True)
class Counts:
    start: datetime
    end: datetime
    supply: SupplyCounts
    verified_hosts: int
    searches: int
    demand: DemandCounts
    booking_conflicts: int
    search_to_booking_seconds: Sequence[float]
    revenue: RevenueCounts
    scans: ScanCounts
    disputes: int
    risk_flags: Mapping[str, int]


def rate(count: int, of: int) -> Rate:
    return Rate(count=count, of=of, rate=round(count / of, 4) if of else None)


def _per(total: int, count: int) -> int | None:
    return round(total / count) if count else None


def summarize(counts: Counts) -> MetricsSummary:
    supply, demand, revenue, scans = counts.supply, counts.demand, counts.revenue, counts.scans
    attempts = demand.created + counts.booking_conflicts
    waits = sorted(counts.search_to_booking_seconds)
    return MetricsSummary(
        period_from=counts.start,
        period_to=counts.end,
        supply=Supply(
            active_listings=supply.live,
            verified_hosts=counts.verified_hosts,
            average_capacity=round(supply.live_capacity / supply.live, 2) if supply.live else None,
            listing_activation=rate(supply.created_live, supply.created),
        ),
        demand=Demand(
            searches=counts.searches,
            booking_attempts=attempts,
            booking_conversion=rate(demand.confirmed, attempts),
            repeat_booking=rate(demand.repeat_bookers, demand.bookers),
            search_to_booking_median_seconds=statistics.median(waits) if waits else None,
            search_sessions_measured=len(waits),
        ),
        revenue=Revenue(
            gmv_paise=revenue.gmv_paise,
            commission_paise=revenue.commission_paise,
            average_booking_value_paise=_per(revenue.gmv_paise, revenue.captured_bookings),
            revenue_per_listing_paise=_per(revenue.gmv_paise, supply.live),
            penalty_revenue_paise=revenue.penalty_paise,
            platform_penalty_paise=revenue.platform_penalty_paise,
        ),
        trust=Trust(
            qr_scans=rate(scans.granted, scans.granted + scans.failed),
            failed_access_attempts=scans.failed,
            booking_conflicts=counts.booking_conflicts,
            payment_failure=rate(revenue.payments_failed, revenue.payments_settled),
            refund=rate(revenue.refunds, revenue.captured_bookings),
            refunded_paise=revenue.refunded_paise,
            dispute=rate(counts.disputes, demand.confirmed),
            risk_flags=sum(counts.risk_flags.values()),
            risk_flags_by_rule=dict(counts.risk_flags),
        ),
    )
