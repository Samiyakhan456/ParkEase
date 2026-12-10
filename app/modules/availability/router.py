"""Availability endpoints (spec 8.5). HTTP only. The Booking module supplies the bookings
these rules must respect (passed into the service, DECISIONS D33) and answers the combined
"is it free" question."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.auth import Capability, Principal
from app.core.clock import UtcDatetime
from app.core.deps import MetaDep, OptionalPrincipalDep, RateLimiterDep, SessionDep, require
from app.core.rate_limit import Rule
from app.modules.availability import service
from app.modules.availability.schemas import (
    AvailabilityResponse,
    BlockPage,
    BlockRequest,
    BlockResponse,
    PutRulesRequest,
    RulesResponse,
)
from app.modules.booking import service as booking_service

router = APIRouter()

AVAILABILITY_PER_IP = Rule("availability_read_ip", 60, 60)  # DECISIONS D36

ListingsDep = Annotated[Principal, Depends(require(Capability.MANAGE_OWN_LISTINGS))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@router.get(
    "/listings/{listing_id}/availability",
    response_model=AvailabilityResponse,
    summary="Free spaces for a window and the next free periods (AVAIL-F4)",
)
def get_availability(
    listing_id: uuid.UUID,
    start: Annotated[UtcDatetime, Query()],
    end: Annotated[UtcDatetime, Query()],
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    principal: OptionalPrincipalDep,
) -> AvailabilityResponse:
    limiter.enforce(AVAILABILITY_PER_IP, meta.ip or "unknown")
    return booking_service.availability(session, principal, listing_id, start, end)


@router.get(
    "/listings/{listing_id}/availability/rules",
    response_model=RulesResponse,
    summary="Weekly opening hours (no rules: open around the clock)",
)
def get_rules(
    listing_id: uuid.UUID, session: SessionDep, principal: OptionalPrincipalDep
) -> RulesResponse:
    return service.get_rules(session, principal, listing_id)


@router.put(
    "/listings/{listing_id}/availability/rules",
    response_model=RulesResponse,
    summary="Replace the weekly opening hours; refused over existing bookings (AVAIL-F2/R5)",
)
def put_rules(
    listing_id: uuid.UUID,
    data: PutRulesRequest,
    principal: ListingsDep,
    session: SessionDep,
    meta: MetaDep,
) -> RulesResponse:
    return service.put_rules(
        session, principal, listing_id, data, meta, holding=booking_service.holding_windows
    )


@router.get(
    "/listings/{listing_id}/availability/blocks",
    response_model=BlockPage,
    summary="Blocked periods that have not ended, soonest first",
)
def list_blocks(
    listing_id: uuid.UUID,
    principal: ListingsDep,
    session: SessionDep,
    limit: Limit = 50,
    offset: Offset = 0,
) -> BlockPage:
    return service.list_blocks(session, principal, listing_id, limit, offset)


@router.post(
    "/listings/{listing_id}/availability/blocks",
    response_model=BlockResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Block a period; refused over existing bookings (AVAIL-F3/R5)",
)
def add_block(
    listing_id: uuid.UUID,
    data: BlockRequest,
    principal: ListingsDep,
    session: SessionDep,
    meta: MetaDep,
) -> BlockResponse:
    return service.add_block(
        session, principal, listing_id, data, meta, holding=booking_service.holding_windows
    )


@router.delete(
    "/listings/{listing_id}/availability/blocks/{block_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a blocked period",
)
def delete_block(
    listing_id: uuid.UUID,
    block_id: uuid.UUID,
    principal: ListingsDep,
    session: SessionDep,
    meta: MetaDep,
) -> Response:
    service.delete_block(session, principal, listing_id, block_id, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
