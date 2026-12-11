"""Booking request and response models (spec 8.6). Instants are ISO-8601 with an offset;
money is integer paise."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.clock import UtcDatetime
from app.modules.availability.schemas import ClosedReason
from app.modules.listing.schemas import BookingType, VehicleType

BookingStatus = Literal[
    "PENDING", "CONFIRMED", "CHECKED_IN", "COMPLETED", "CANCELLED", "EXPIRED", "FAILED"
]
Unit = Literal["hour", "day", "month"]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteRequest(_WriteModel):
    listing_id: uuid.UUID
    booking_type: BookingType
    start_time: UtcDatetime
    end_time: UtcDatetime = Field(
        description="For MONTHLY: the same local date and time 1-12 months after the start"
    )
    vehicle_type: VehicleType | None = Field(
        default=None, description="Checked against the listing when given"
    )


class CreateBookingRequest(QuoteRequest):
    vehicle_type: VehicleType


class PriceBreakdown(BaseModel):
    units: int = Field(description="Started hours, started 24-hour days, or calendar months")
    unit: Unit
    unit_price_paise: int
    amount_paise: int
    currency: str


class CancellationTerms(BaseModel):
    """Spec 2.3, snapshotted into each booking (BOOK-R7). Applies once the booking is paid."""

    full_refund_until: datetime = Field(description="Cancel by then for a full refund")
    partial_refund_bps: int = Field(description="Share refunded until the start (5000 = 50%)")
    no_refund_from: datetime = Field(description="The start: no refund from then on")


class OverstayTerms(BaseModel):
    grace_minutes: int
    block_minutes: int
    fee_per_block_paise: int


class QuoteResponse(BaseModel):
    """BOOK-F3: the price, whether the window is free, and the terms that would apply."""

    listing_id: uuid.UUID
    booking_type: BookingType
    start_time: datetime
    end_time: datetime
    price: PriceBreakdown
    available: bool
    free_slots: int
    reason: ClosedReason | None = Field(description="Why the window cannot be booked")
    cancellation: CancellationTerms
    overstay: OverstayTerms
    hold_minutes: int = Field(description="How long a new booking holds its space unpaid")


class BookingListing(BaseModel):
    id: uuid.UUID
    title: str
    formatted_address: str | None
    latitude: float
    longitude: float
    photo_url: str | None


class BookingResponse(BaseModel):
    id: uuid.UUID
    listing: BookingListing
    slot_index: int = Field(description="Which of the listing's spaces (1..capacity)")
    booking_type: BookingType
    start_time: datetime
    end_time: datetime
    vehicle_type: VehicleType
    status: BookingStatus
    price: PriceBreakdown
    reserved_until: datetime | None = Field(
        description="While PENDING: the hold ends then unless the booking is paid"
    )
    cancellation: CancellationTerms
    overstay: OverstayTerms
    refund_if_cancelled_paise: int | None = Field(
        description="What cancelling now would refund; null when it cannot be cancelled"
    )
    payment_id: uuid.UUID | None = Field(description="The booking's payment (GET /payments/{id})")
    checked_in_at: datetime | None = Field(None, description="When the driver entered")
    checked_out_at: datetime | None = Field(None, description="When the driver left")
    late_fee_paise: int = Field(
        0,
        description="Owed for leaving after the grace period (spec 8.10); its collection is "
        "the PENALTY payment in GET /payments?booking_id=",
    )
    cancel_reason: str | None
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class BookingPage(BaseModel):
    items: list[BookingResponse]
    limit: int
    offset: int
    total: int


class CancelBookingRequest(_WriteModel):
    reason: str | None = Field(
        default=None, max_length=300, description="Required when an admin cancels"
    )


class CancelledBooking(BookingResponse):
    refund_paise: int = Field(
        description="Returned to the payment's method under the booking's cancellation policy; "
        "the refund shows in GET /payments once paid out"
    )


class HostBookingResponse(BaseModel):
    """A booking of one of the host's listings: no driver contact details."""

    id: uuid.UUID
    listing_id: uuid.UUID
    listing_title: str
    slot_index: int
    booking_type: BookingType
    start_time: datetime
    end_time: datetime
    vehicle_type: VehicleType
    status: BookingStatus
    amount_paise: int
    currency: str
    created_at: datetime


class HostBookingPage(BaseModel):
    items: list[HostBookingResponse]
    limit: int
    offset: int
    total: int


class AdminBooking(BookingResponse):
    """ADMIN-F4: a booking and whose it is."""

    user_id: uuid.UUID


class AdminBookingPage(BaseModel):
    items: list[AdminBooking]
    limit: int
    offset: int
    total: int


class StatusChange(BaseModel):
    from_status: BookingStatus | None
    to_status: BookingStatus
    actor: str = Field(description="driver, host, admin, system, payment or access")
    reason: str | None
    request_id: str | None
    at: datetime


class AdminBookingDetail(AdminBooking):
    history: list[StatusChange]
