"""Dispute endpoints (spec 8.15, ADMIN-F7). HTTP only: rate limits and status codes here;
every rule lives in service.py."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Query, status

from app.core.deps import AdminDep, MetaDep, PrincipalDep, RateLimiterDep, SessionDep
from app.core.rate_limit import Rule
from app.modules.dispute import service
from app.modules.dispute.schemas import (
    AdminDispute,
    AdminDisputePage,
    DisputeList,
    DisputeResponse,
    DisputeStatus,
    OpenDisputeRequest,
    UpdateDisputeRequest,
)

router = APIRouter()

# Rate limits (spec 16.3; values in docs/DECISIONS.md D67).
OPEN_PER_USER = Rule("dispute_open_user", 10, 86_400)

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@router.post(
    "/bookings/{booking_id}/disputes",
    response_model=DisputeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Dispute a booking: its driver or its listing's host (ADMIN-F7)",
    responses={
        404: {"description": "Not your booking or listing, or no such booking"},
        409: {"description": "INVALID_TRANSITION (not disputable) or DISPUTE_ALREADY_OPEN"},
    },
)
def open_dispute(
    booking_id: uuid.UUID,
    data: OpenDisputeRequest,
    principal: PrincipalDep,
    session: SessionDep,
    limiter: RateLimiterDep,
) -> DisputeResponse:
    limiter.enforce(OPEN_PER_USER, str(principal.user_id))
    return service.open_dispute(session, principal, booking_id, data)


@router.get(
    "/disputes/mine",
    response_model=DisputeList,
    summary="Disputes about your bookings or your listings, newest first",
)
def my_disputes(principal: PrincipalDep, session: SessionDep, limit: Limit = 100) -> DisputeList:
    return service.list_mine(session, principal, limit)


@router.get(
    "/disputes/{dispute_id}",
    response_model=DisputeResponse,
    summary="One dispute you are part of",
)
def get_dispute(
    dispute_id: uuid.UUID, principal: PrincipalDep, session: SessionDep
) -> DisputeResponse:
    return service.get_dispute(session, principal, dispute_id)


@router.get(
    "/admin/disputes",
    response_model=AdminDisputePage,
    summary="Disputes, oldest first (status=OPEN by default; ALL for every one)",
)
def admin_disputes(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[DisputeStatus | Literal["ALL"], Query(alias="status")] = "OPEN",
    limit: Limit = 50,
    offset: Offset = 0,
) -> AdminDisputePage:
    return service.list_disputes(session, None if state == "ALL" else state, limit, offset)


@router.get("/admin/disputes/{dispute_id}", response_model=AdminDispute, summary="One dispute")
def admin_dispute(dispute_id: uuid.UUID, _: AdminDep, session: SessionDep) -> AdminDispute:
    return service.admin_get(session, dispute_id)


@router.patch(
    "/admin/disputes/{dispute_id}",
    response_model=AdminDispute,
    summary="Review or settle a dispute: RESOLVED (optional refund) or REJECTED, audited",
)
def update_dispute(
    dispute_id: uuid.UUID,
    data: UpdateDisputeRequest,
    principal: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> AdminDispute:
    return service.update(session, principal, dispute_id, data, meta)
