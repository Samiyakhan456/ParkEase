"""Earnings and payout endpoints (spec 8.12). HTTP only: the Idempotency-Key header, query
parameters and status codes here; every rule lives in service.py."""

import uuid
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Header, Query, Request

from app.core.auth import Capability, Principal
from app.core.clock import UtcDatetime
from app.core.deps import AdminDep, IdempotencyCacheDep, MetaDep, SessionDep, require
from app.modules.earnings import service
from app.modules.earnings.providers import PayoutProvider
from app.modules.earnings.schemas import (
    AdminPayoutPage,
    EarningsReport,
    PayoutPage,
    PayoutRun,
    PayoutStatus,
)

router = APIRouter()

HostBusinessDep = Annotated[Principal, Depends(require(Capability.VIEW_OWN_LISTING_BUSINESS))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


def get_payout_provider(request: Request) -> PayoutProvider:
    return cast(PayoutProvider, request.app.state.payout_provider)


ProviderDep = Annotated[PayoutProvider, Depends(get_payout_provider)]


@router.get(
    "/hosts/me/earnings",
    response_model=EarningsReport,
    response_model_by_alias=True,
    summary="Your earnings: the period's figures, balances now, and per booking (EARN-F1..F6)",
)
def my_earnings(
    principal: HostBusinessDep,
    session: SessionDep,
    start: Annotated[UtcDatetime | None, Query(alias="from")] = None,
    end: Annotated[UtcDatetime | None, Query(alias="to")] = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> EarningsReport:
    return service.report(session, principal, start, end, limit, offset)


@router.get(
    "/hosts/me/payouts",
    response_model=PayoutPage,
    summary="Your payouts, newest first (EARN-F6..F8)",
)
def my_payouts(
    principal: HostBusinessDep, session: SessionDep, limit: Limit = 20, offset: Offset = 0
) -> PayoutPage:
    return service.my_payouts(session, principal, limit, offset)


@router.get(
    "/admin/payouts",
    response_model=AdminPayoutPage,
    summary="Payouts, newest first (status=ALL by default)",
)
def admin_payouts(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[PayoutStatus | Literal["ALL"], Query(alias="status")] = "ALL",
    host_id: uuid.UUID | None = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AdminPayoutPage:
    return service.list_payouts(session, None if state == "ALL" else state, host_id, limit, offset)


@router.post(
    "/admin/payouts/process",
    response_model=PayoutRun,
    summary="Make and send payouts now (also run weekly by the worker); Idempotency-Key required",
)
def process_payouts(
    principal: AdminDep,
    session: SessionDep,
    provider: ProviderDep,
    meta: MetaDep,
    idempotency_cache: IdempotencyCacheDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> PayoutRun:
    return service.admin_process(
        session, principal, provider, idempotency_key, meta, idempotency_cache
    )
