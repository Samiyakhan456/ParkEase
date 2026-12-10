"""Booking endpoints (spec 8.6). HTTP only: rate limits, the Idempotency-Key header and status
codes here; every rule lives in service.py."""

import uuid
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import JSONResponse

from app.core.auth import Capability, Principal
from app.core.deps import (
    MetaDep,
    OptionalPrincipalDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
    require,
)
from app.core.rate_limit import Rule
from app.modules.booking import service
from app.modules.booking.schemas import (
    BookingPage,
    BookingResponse,
    BookingStatus,
    CancelBookingRequest,
    CancelledBooking,
    CreateBookingRequest,
    HostBookingPage,
    QuoteRequest,
    QuoteResponse,
)
from app.modules.payment import service as payment_service

router = APIRouter()

# Rate limits (spec 16.3; values in docs/DECISIONS.md D36).
QUOTE_PER_IP = Rule("booking_quote_ip", 60, 60)
CREATE_PER_USER = Rule("booking_create_user", 20, 60)

BookerDep = Annotated[Principal, Depends(require(Capability.BOOK_AND_PAY))]
HostBusinessDep = Annotated[Principal, Depends(require(Capability.VIEW_OWN_LISTING_BUSINESS))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Required: a new random value (a UUID) per booking; the same value when "
        "retrying it returns the first response",
    ),
]


@router.post(
    "/bookings/quote",
    response_model=QuoteResponse,
    summary="Price a booking window and check it is free; reserves nothing (BOOK-F3)",
)
def quote(
    data: QuoteRequest,
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    principal: OptionalPrincipalDep,
) -> QuoteResponse:
    limiter.enforce(QUOTE_PER_IP, meta.ip or "unknown")
    return service.quote(session, principal, data)


@router.post(
    "/bookings",
    status_code=status.HTTP_201_CREATED,
    response_model=BookingResponse,
    summary="Reserve a space: a PENDING booking that holds a slot until paid, with its "
    "payment opened (BOOK-F1/F4, spec 10)",
    responses={409: {"description": "NO_AVAILABILITY"}, 422: {"description": "Invalid"}},
)
def create_booking(
    data: CreateBookingRequest,
    principal: BookerDep,
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    settings: SettingsDep,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    limiter.enforce(CREATE_PER_USER, str(principal.user_id))
    result = service.create_booking(
        session,
        principal,
        data,
        idempotency_key,
        meta,
        open_payment=partial(
            payment_service.open_booking_payment, provider=settings.payment_provider
        ),
    )
    headers = {"Idempotent-Replayed": "true"} if result.replayed else None
    return JSONResponse(result.body, status_code=result.status_code, headers=headers)


@router.get("/bookings", response_model=BookingPage, summary="Your bookings, newest first")
def list_my_bookings(
    principal: BookerDep,
    session: SessionDep,
    status_filter: Annotated[BookingStatus | None, Query(alias="status")] = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> BookingPage:
    return service.list_my_bookings(session, principal, status_filter, limit, offset)


@router.get(
    "/bookings/{booking_id}",
    response_model=BookingResponse,
    summary="One of your bookings (admins: any booking)",
)
def get_booking(
    booking_id: uuid.UUID, principal: BookerDep, session: SessionDep
) -> BookingResponse:
    return service.get_booking(session, principal, booking_id)


@router.post(
    "/bookings/{booking_id}/cancel",
    response_model=CancelledBooking,
    summary="Cancel a booking before check-in; the refund follows its policy (BOOK-F6)",
)
def cancel_booking(
    booking_id: uuid.UUID,
    principal: BookerDep,
    session: SessionDep,
    meta: MetaDep,
    data: CancelBookingRequest | None = None,
) -> CancelledBooking:
    reason = None if data is None else data.reason
    return service.cancel_booking(session, principal, booking_id, reason, meta)


@router.get(
    "/hosts/me/bookings",
    response_model=HostBookingPage,
    summary="Bookings of your listings, latest start first",
)
def list_host_bookings(
    principal: HostBusinessDep,
    session: SessionDep,
    status_filter: Annotated[BookingStatus | None, Query(alias="status")] = None,
    listing_id: uuid.UUID | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> HostBookingPage:
    return service.list_host_bookings(session, principal, status_filter, listing_id, limit, offset)
