"""`GET /api/v1/config/public` (spec 14.3): settings the browser needs before its first call.

Only values that are safe to publish: map defaults, currency, search limits, the booking
limits, the current cancellation and overstay terms (spec 14.3), and the hosting terms shown
on the Fees page (default commission, minimum payout, the host's share of late fees; DECISIONS
D86). A booking keeps the terms of the moment it was made (its `pricing_snapshot`).
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core import platform_config
from app.core.config import Settings
from app.core.deps import SessionDep
from app.core.platform_config import CancellationPolicy, PenaltyPolicy

router = APIRouter(tags=["configuration"])

CURRENCY = "INR"


class MapDefaults(BaseModel):
    center_latitude: float
    center_longitude: float
    zoom: int


class SearchLimits(BaseModel):
    default_radius_m: int
    max_radius_m: int
    max_bbox_degrees: float
    max_page_size: int


class BookingLimits(BaseModel):
    timezone: str
    min_duration_minutes: int
    hourly_max_hours: int
    daily_max_days: int
    monthly_max_months: int
    max_advance_days: int
    hold_minutes: int
    cancellation: CancellationPolicy
    overstay: PenaltyPolicy


class HostingTerms(BaseModel):
    commission_bps: int  # the default; a host may have their own rate
    min_payout_paise: int
    late_fee_host_share_bps: int


class PublicConfig(BaseModel):
    currency: str
    map: MapDefaults
    search: SearchLimits
    booking: BookingLimits
    hosting: HostingTerms
    place_search_enabled: bool


# Upper bound for `limit` on list and search endpoints (spec 2.3).
MAX_PAGE_SIZE = 100


@router.get("/config/public", summary="Public client configuration")
def public_config(request: Request, session: SessionDep) -> PublicConfig:
    settings: Settings = request.app.state.settings
    policies = platform_config.load_policies(session)
    session.rollback()  # read-only
    return PublicConfig(
        currency=CURRENCY,
        map=MapDefaults(
            center_latitude=settings.map_center_lat,
            center_longitude=settings.map_center_lng,
            zoom=settings.map_zoom,
        ),
        search=SearchLimits(
            default_radius_m=settings.search_default_radius_m,
            max_radius_m=settings.search_max_radius_m,
            max_bbox_degrees=settings.search_max_bbox_degrees,
            max_page_size=MAX_PAGE_SIZE,
        ),
        booking=BookingLimits(
            timezone=platform_config.BOOKING_TIMEZONE,
            min_duration_minutes=platform_config.MIN_DURATION_MINUTES,
            hourly_max_hours=platform_config.HOURLY_MAX_HOURS,
            daily_max_days=platform_config.DAILY_MAX_DAYS,
            monthly_max_months=platform_config.MONTHLY_MAX_MONTHS,
            max_advance_days=platform_config.MAX_ADVANCE_DAYS,
            hold_minutes=policies.reservation_ttl_minutes,
            cancellation=policies.cancellation_policy,
            overstay=policies.penalty_policy,
        ),
        hosting=HostingTerms(
            commission_bps=policies.commission_bps_default,
            min_payout_paise=policies.min_payout_paise,
            late_fee_host_share_bps=policies.penalty_host_share_bps,
        ),
        place_search_enabled=settings.geocoder != "none",
    )
