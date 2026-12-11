"""Booking endpoints (spec 8.6). HTTP only: rate limits, the Idempotency-Key header and status
codes here; every rule lives in service.py."""

import uuid
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import JSONResponse

from app.core.auth import Capability, Principal
from app.core.clock import UtcDatetime
from app.core.deps import (
    AdminDep,
    IdempotencyCacheDep,
    LocksDep,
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
    AdminBookingDetail,
    AdminBookingPage,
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
    locks: LocksDep,
    idempotency_cache: IdempotencyCacheDep,
    idempotency_key: IdempotencyKey = None,
    search_session: Annotated[
        str | None,
        Header(
            alias="X-Search-Session",
            description="The browser tab's search session, for search-to-booking time",
        ),
    ] = None,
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
        search_session=search_session,
        locks=locks,
        idempotency_cache=idempotency_cache,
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


# ---------- admin (ADMIN-F4) ----------


@router.get(
    "/admin/bookings",
    response_model=AdminBookingPage,
    summary="Bookings by status, driver, listing and start time, latest start first",
)
def admin_bookings(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[BookingStatus | None, Query(alias="status")] = None,
    user_id: uuid.UUID | None = None,
    listing_id: uuid.UUID | None = None,
    start: Annotated[
        UtcDatetime | None, Query(alias="from", description="Starts at or after")
    ] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to", description="Starts before")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> AdminBookingPage:
    return service.admin_list(session, state, user_id, listing_id, start, end, limit, offset)


@router.get(
    "/admin/bookings/{booking_id}",
    response_model=AdminBookingDetail,
    summary="One booking with its status history",
)
def admin_booking(booking_id: uuid.UUID, _: AdminDep, session: SessionDep) -> AdminBookingDetail:
    return service.admin_get(session, booking_id)
