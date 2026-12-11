"""Administration API models (spec 8.15: audit logs, configuration, metrics summary)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AuditLogEntry(BaseModel):
    id: int
    actor_id: uuid.UUID | None
    actor_role: str | None
    action: str
    entity_type: str
    entity_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str | None
    ip: str | None
    created_at: datetime


class AuditLogPage(BaseModel):
    items: list[AuditLogEntry]
    limit: int
    offset: int
    total: int


class ConfigItem(BaseModel):
    key: str
    value: Any = Field(description="The value in force: the stored one, or the default")
    default: Any
    stored: bool = Field(description="Whether an admin has set it (false: the default)")
    updated_by: uuid.UUID | None
    updated_at: datetime | None


class ConfigView(BaseModel):
    items: list[ConfigItem]


class ConfigUpdate(BaseModel):
    values: dict[str, Any] = Field(
        description="Keys to change and their new values; null sets a key back to its default",
        min_length=1,
        max_length=20,
    )


class Rate(BaseModel):
    """`count` of `of`; `rate` is null when there is nothing to divide by."""

    count: int
    of: int
    rate: float | None


class Supply(BaseModel):
    active_listings: int = Field(description="Listings searchable now")
    verified_hosts: int
    average_capacity: float | None = Field(description="Spaces per active listing")
    listing_activation: Rate = Field(description="Listings made in the period that are active")


class Demand(BaseModel):
    searches: int
    booking_attempts: int = Field(description="Bookings made plus requests that found no space")
    booking_conversion: Rate = Field(description="Bookings confirmed of booking attempts")
    repeat_booking: Rate = Field(description="Drivers with 2+ confirmed bookings of those with 1+")
    search_to_booking_median_seconds: float | None = Field(
        description="Median time from a search session's first search to its booking"
    )
    search_sessions_measured: int


class Revenue(BaseModel):
    gmv_paise: int = Field(description="Booking payments captured")
    commission_paise: int = Field(description="Platform commission, after refunds")
    average_booking_value_paise: int | None
    revenue_per_listing_paise: int | None = Field(description="GMV per active listing")
    penalty_revenue_paise: int = Field(description="Late fees collected (all shares)")
    platform_penalty_paise: int = Field(description="The platform's share of late fees")


class Trust(BaseModel):
    qr_scans: Rate = Field(description="QR scans granted of all QR scans")
    failed_access_attempts: int
    booking_conflicts: int = Field(description="Booking requests that found no free space")
    payment_failure: Rate = Field(description="Failed of settled booking payments")
    refund: Rate = Field(description="Bookings refunded of bookings captured")
    refunded_paise: int
    dispute: Rate = Field(description="Disputes opened of bookings confirmed")
    risk_flags: int = Field(description="Fraud attempts: risk flags raised")
    risk_flags_by_rule: dict[str, int]


class MetricsSummary(BaseModel):
    """Spec 20.3. Counts in the period [from, to), except where a field says "now"."""

    period_from: datetime = Field(serialization_alias="from")
    period_to: datetime = Field(serialization_alias="to")
    supply: Supply
    demand: Demand
    revenue: Revenue
    trust: Trust
