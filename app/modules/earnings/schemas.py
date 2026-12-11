"""Earnings and payout API models (spec 8.12)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

PayoutStatus = Literal["PENDING", "PROCESSING", "COMPLETED", "FAILED"]
MoneyState = Literal["PENDING", "HELD", "AVAILABLE", "PAID", "NONE"]


class Figures(BaseModel):
    """net = gross - commission - refunds + penalty_share."""

    gross_paise: int = Field(description="Booking payments captured")
    commission_paise: int = Field(description="Platform commission kept (after refunds)")
    refunds_paise: int = Field(description="Refunded to drivers")
    penalty_share_paise: int = Field(description="Your share of late fees")
    net_paise: int = Field(description="What you earn")


class Balances(BaseModel):
    pending_paise: int = Field(description="Bookings not completed yet")
    held_paise: int = Field(description="Held while a dispute is open")
    available_paise: int = Field(description="Paid out with the next payout")
    paid_paise: int = Field(description="Paid out so far")
    min_payout_paise: int = Field(description="A payout is made once available reaches this")


class BookingEarning(Figures):
    booking_id: uuid.UUID
    listing_id: uuid.UUID
    listing_title: str | None
    start_time: datetime
    end_time: datetime
    booking_status: str
    state: MoneyState = Field(description="Where this booking's money is now")


class EarningsReport(BaseModel):
    """EARN-F1..F6: the period's figures (money recorded from `from` to `to`), balances as
    they stand now, and the period's figures per booking."""

    period_from: datetime = Field(serialization_alias="from")
    period_to: datetime = Field(serialization_alias="to")
    totals: Figures
    balances: Balances
    bookings: list[BookingEarning]
    limit: int
    offset: int
    total: int


class PayoutItemResponse(BaseModel):
    booking_id: uuid.UUID
    amount_paise: int


class PayoutResponse(Figures):
    id: uuid.UUID
    status: PayoutStatus
    period_start: datetime | None
    period_end: datetime | None
    provider_reference: str | None
    failure_reason: str | None
    created_at: datetime
    completed_at: datetime | None
    items: list[PayoutItemResponse]


class PayoutPage(BaseModel):
    items: list[PayoutResponse]
    limit: int
    offset: int
    total: int


class AdminPayout(PayoutResponse):
    host_id: uuid.UUID
    attempts: int
    updated_at: datetime


class AdminPayoutPage(BaseModel):
    items: list[AdminPayout]
    limit: int
    offset: int
    total: int


class PayoutRun(BaseModel):
    """What one run of the payout job did."""

    created: int = Field(description="Payouts made")
    completed: int = Field(description="Payouts the provider sent")
    failed: int = Field(description="Payouts the provider refused")
