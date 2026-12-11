"""Payment endpoints (spec 8.7). HTTP only: the raw webhook body, rate limits, the
Idempotency-Key header and status codes here; every rule lives in service.py."""

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse

from app.core.auth import Capability, Principal
from app.core.deps import (
    AdminDep,
    IdempotencyCacheDep,
    MetaDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
    require,
)
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.rate_limit import Rule
from app.modules.payment import service
from app.modules.payment.providers.base import PaymentProvider
from app.modules.payment.schemas import (
    AdminPaymentDetail,
    AdminPaymentPage,
    AdminRefundRequest,
    CreateIntentRequest,
    PaymentIntentResponse,
    PaymentPage,
    PaymentResponse,
    PaymentStatus,
    PaymentType,
    PenaltyPage,
    PenaltyResponse,
    WaivePenaltyRequest,
    WebhookResponse,
)
from app.modules.payment.service import PenaltyFilter

log = get_logger("app.payment")
router = APIRouter()

# Rate limits (spec 16.3; DECISIONS D53).
INTENT_PER_USER = Rule("payment_intent_user", 30, 60)

PayerDep = Annotated[Principal, Depends(require(Capability.BOOK_AND_PAY))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


def get_payment_provider(request: Request) -> PaymentProvider:
    return cast(PaymentProvider, request.app.state.payment_provider)


async def read_raw_body(request: Request) -> bytes:
    """The body exactly as sent: the signature covers these bytes (spec 11.3 step 1)."""
    return await request.body()


ProviderDep = Annotated[PaymentProvider, Depends(get_payment_provider)]
RawBody = Annotated[bytes, Depends(read_raw_body)]


@router.post(
    "/payments/intents",
    response_model=PaymentIntentResponse,
    summary="Start paying your booking, or get the payment already started (PAY-F1/F2)",
    responses={409: {"description": "The booking can no longer be paid"}},
)
def create_intent(
    data: CreateIntentRequest,
    principal: PayerDep,
    session: SessionDep,
    provider: ProviderDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> PaymentIntentResponse:
    limiter.enforce(INTENT_PER_USER, str(principal.user_id))
    return service.create_intent(
        session, principal, provider, data.booking_id, mock_gateway=settings.mock_gateway_enabled
    )


@router.get("/payments", response_model=PaymentPage, summary="Your payments and refunds (PAY-F8)")
def list_my_payments(
    principal: PayerDep,
    session: SessionDep,
    payment_type: PaymentType | None = None,
    status_filter: Annotated[PaymentStatus | None, Query(alias="status")] = None,
    booking_id: uuid.UUID | None = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> PaymentPage:
    return service.list_my_payments(
        session, principal, payment_type, status_filter, limit, offset, booking_id
    )


@router.get(
    "/payments/{payment_id}",
    response_model=PaymentResponse,
    summary="One of your payments (admins: any payment)",
)
def get_payment(payment_id: uuid.UUID, principal: PayerDep, session: SessionDep) -> PaymentResponse:
    return service.get_payment(session, principal, payment_id)


@router.post(
    "/webhooks/payments/{provider_name}",
    response_model=WebhookResponse,
    summary="Payment provider webhook: signed, idempotent (spec 11.3)",
    responses={401: {"description": "INVALID_SIGNATURE"}, 404: {"description": "Unknown"}},
)
def payment_webhook(
    provider_name: str,
    request: Request,
    body: RawBody,
    session: SessionDep,
    provider: ProviderDep,
    settings: SettingsDep,
) -> WebhookResponse:
    if provider_name != provider.name:  # only the configured provider's webhooks
        raise AppError("NOT_FOUND", "No such payment provider.", 404)
    result = service.handle_webhook(
        session, provider, dict(request.headers), body, policy=settings.payment_policy
    )
    if result.settle:
        try:
            service.settle_now(session, provider, result.payment_id)
        except Exception:  # the outbox handler and reconciliation retry it (spec 11.3)
            session.rollback()
            log.exception("payment.settle_failed", payment_id=str(result.payment_id))
    return WebhookResponse(status=result.status)


@router.post(
    "/admin/payments/{payment_id}/refund",
    status_code=201,
    response_model=PaymentResponse,
    summary="Refund part or all of a payment (admin, audited; ADMIN-F6)",
    responses={409: {"description": "REFUND_EXCEEDS_CAPTURED or not captured"}},
)
def admin_refund(
    payment_id: uuid.UUID,
    data: AdminRefundRequest,
    principal: AdminDep,
    session: SessionDep,
    provider: ProviderDep,
    meta: MetaDep,
    idempotency_cache: IdempotencyCacheDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> JSONResponse:
    result = service.admin_refund(
        session, principal, provider, payment_id, data, idempotency_key, meta, idempotency_cache
    )
    headers = {"Idempotent-Replayed": "true"} if result.replayed else None
    return JSONResponse(result.body, status_code=result.status_code, headers=headers)


# ---------- admin lookup (ADMIN-F5) ----------


@router.get(
    "/admin/payments",
    response_model=AdminPaymentPage,
    summary="Payments, refunds and late fees, newest first (admin)",
)
def admin_payments(
    _: AdminDep,
    session: SessionDep,
    booking_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    payment_type: PaymentType | None = None,
    status_filter: Annotated[PaymentStatus | None, Query(alias="status")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AdminPaymentPage:
    return service.admin_list_payments(
        session, booking_id, user_id, status_filter, payment_type, limit, offset
    )


@router.get(
    "/admin/payments/{payment_id}",
    response_model=AdminPaymentDetail,
    summary="One payment with its history and ledger entries (admin)",
)
def admin_payment(payment_id: uuid.UUID, _: AdminDep, session: SessionDep) -> AdminPaymentDetail:
    return service.admin_get_payment(session, payment_id)


# ---------- late fees (spec 11.5) ----------


@router.get(
    "/admin/penalties",
    response_model=PenaltyPage,
    summary="Late fees: owed, needing attention, collected or waived (admin; PEN-F7)",
)
def list_penalties(
    principal: AdminDep,
    session: SessionDep,
    state: PenaltyFilter = "owed",
    limit: Limit = 20,
    offset: Offset = 0,
) -> PenaltyPage:
    return service.list_penalties(session, state, limit, offset)


@router.post(
    "/admin/penalties/{payment_id}/retry",
    response_model=PenaltyResponse,
    summary="Charge an owed late fee now (admin, audited; spec 11.5)",
    responses={409: {"description": "Already collected, waived, or being charged"}},
)
def retry_penalty(
    payment_id: uuid.UUID,
    principal: AdminDep,
    session: SessionDep,
    provider: ProviderDep,
    meta: MetaDep,
) -> PenaltyResponse:
    return service.admin_retry_penalty(session, principal, provider, payment_id, meta)


@router.post(
    "/admin/penalties/{payment_id}/waive",
    response_model=PenaltyResponse,
    summary="Waive an owed late fee, with a reason (admin, audited; spec 11.5)",
    responses={409: {"description": "Already collected, or being charged"}},
)
def waive_penalty(
    payment_id: uuid.UUID,
    data: WaivePenaltyRequest,
    principal: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> PenaltyResponse:
    return service.waive_penalty(session, principal, payment_id, data, meta)
