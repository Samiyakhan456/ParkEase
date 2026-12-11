"""Payment service (spec 8.7, 11): the only code that writes `payments`, `payment_events` and
`ledger_entries` (spec 6.2 rule 1).

The life of a booking payment:
  1. `POST /bookings` opens it (`CREATED`) in the booking's own transaction
     (`open_booking_payment`, passed to the Booking module by its router).
  2. `POST /payments/intents` asks the provider for a checkout (`PENDING`). The provider is
     called with no transaction open, and its answer is applied in a new one (spec 16.2).
  3. The provider's signed webhook moves it on (`AUTHORIZED`, `CAPTURED` or `FAILED`), only
     along legal transitions; a repeated event is a no-op (PAY-R2/R3) and an event that would
     move it backwards is stored as `OUT_OF_ORDER` and changes nothing (spec 11.3).
  4. Capture writes the ledger entries and a `payment.captured` event. Right after the commit,
     the webhook request confirms the booking (`settle_now`); if that fails, the outbox
     handler retries it, and the reconciliation job catches anything still unsettled
     (PAY-R4). A booking that can no longer be had is refunded in full (spec 9.1).
Refunds are `REFUND` payments linked to the original (PAY-R5), requested in the transaction
that decides them and paid out by the provider afterwards (`pay_refund`, the refund job).

Late fees (spec 8.10, 11.5) are `PENALTY` payments, one per booking (key `penalty:{booking_id}`,
PEN-R4), opened by the `booking.completed` handler and charged to the driver's saved method by
the collection job, again with no transaction open during the call. The exit and the completed
booking never depend on it (PEN-R5/R7): a failed charge leaves the fee `FAILED` and owed, and
it is retried with backoff up to five times, then left for an admin to retry or waive.
"""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit, clock, idempotency, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.idempotency import IdempotencyCache
from app.core.logging import get_logger
from app.core.metrics import PAYMENT_WEBHOOKS, PAYMENTS_SETTLED
from app.core.outbox import backoff
from app.modules.booking import service as booking_service
from app.modules.dispute import service as dispute_service
from app.modules.payment import ledger
from app.modules.payment.models import LedgerEntry, Payment, PaymentEvent
from app.modules.payment.providers.base import (
    InvalidPayload,
    InvalidSignature,
    PaymentProvider,
    ProviderError,
    ProviderEvent,
)
from app.modules.payment.providers.mock import MockGateway, MockOutcome
from app.modules.payment.schemas import (
    AdminPayment,
    AdminPaymentDetail,
    AdminPaymentPage,
    AdminRefundRequest,
    CollectionStatus,
    LedgerEntryView,
    MockGatewayDelivery,
    MockGatewayResponse,
    PaymentEventView,
    PaymentIntentResponse,
    PaymentPage,
    PaymentResponse,
    PaymentStatus,
    PaymentType,
    PenaltyPage,
    PenaltyResponse,
    WaivePenaltyRequest,
)

log = get_logger("app.payment")

# Outbox topics (ids and amounts only).
PAYMENT_AUTHORIZED = "payment.authorized"
PAYMENT_CAPTURED = "payment.captured"
PAYMENT_FAILED = "payment.failed"
PAYMENT_REFUNDED = "payment.refunded"
PENALTY_CHARGED = "payment.penalty_charged"
PENALTY_FAILED = "payment.penalty_failed"
PENALTY_WAIVED = "payment.penalty_waived"
REFUND_SCOPE = "payment.refund"

PaymentPolicy = Literal["capture_on_success", "authorize_then_capture"]

# Provider-driven transitions of BOOKING and PENALTY payments (spec 11.3 step 4). Refunds
# move CAPTURED -> PARTIALLY_REFUNDED -> REFUNDED as they are paid out.
TRANSITIONS: dict[str, frozenset[str]] = {
    "CREATED": frozenset({"PENDING", "AUTHORIZED", "CAPTURED", "FAILED"}),
    "PENDING": frozenset({"AUTHORIZED", "CAPTURED", "FAILED"}),
    "AUTHORIZED": frozenset({"CAPTURED"}),
    "CAPTURED": frozenset({"PARTIALLY_REFUNDED", "REFUNDED"}),
    "PARTIALLY_REFUNDED": frozenset({"REFUNDED"}),
    "FAILED": frozenset(),
    "REFUNDED": frozenset(),
    "WAIVED": frozenset(),
}
EVENT_STATUS: dict[str, str] = {
    "authorized": "AUTHORIZED",
    "captured": "CAPTURED",
    "failed": "FAILED",
}
REFUNDABLE = frozenset({"CAPTURED", "PARTIALLY_REFUNDED"})
# How long reconciliation leaves a settled-looking payment to the webhook request and the
# outbox handler before it steps in.
SETTLE_GRACE = timedelta(seconds=30)
RECONCILE_RETRY = timedelta(minutes=5)
REFUND_LEASE = timedelta(minutes=2)  # a refund claimed by a worker that died is retried then
MAX_REFUND_ATTEMPTS = 5
# Late fees (spec 11.5; DECISIONS D63): five automatic attempts, 30 min, 1 h, 2 h and 4 h apart.
MAX_PENALTY_ATTEMPTS = 5
PENALTY_RETRY_BASE_SECONDS = 1800.0
PENALTY_LEASE = timedelta(minutes=2)  # a charge claimed by a worker that died is retried then
OWED = ("CREATED", "PENDING", "FAILED")  # a late fee still to be collected


@dataclass(frozen=True)
class WebhookResult:
    status: Literal["applied", "duplicate", "ignored"]
    payment_id: uuid.UUID
    settle: bool  # the booking should be confirmed now


@dataclass(frozen=True)
class CreatedRefund:
    status_code: int
    body: dict[str, Any]
    replayed: bool


# ---------- errors ----------


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "That payment does not exist.", 404)


def provider_unavailable() -> AppError:
    return AppError(
        "PROVIDER_UNAVAILABLE",
        "The payment provider could not be reached. Please try again shortly.",
        503,
    )


def _not_payable(status: str) -> AppError:
    message = (
        "The hold on this booking has ended, so it can no longer be paid. Book again."
        if status in {"PENDING", "EXPIRED"}
        else f"A {status.lower().replace('_', ' ')} booking cannot be paid."
    )
    return AppError("INVALID_TRANSITION", message, 409, {"status": status})


# ---------- small helpers ----------


def _lock(session: Session, payment_id: uuid.UUID) -> Payment | None:
    return session.get(Payment, payment_id, with_for_update=True, populate_existing=True)


def _record(
    session: Session,
    payment: Payment,
    event_type: str,
    from_status: str | None,
    to_status: str | None,
    *,
    payload: dict[str, Any] | None = None,
) -> None:
    """A change made by ParkEase itself (PAY-R6): an `internal:` event id."""
    session.add(
        PaymentEvent(
            payment_id=payment.id,
            provider=payment.provider,
            provider_event_id=f"internal:{uuid.uuid4()}",
            event_type=event_type,
            from_status=from_status,
            to_status=to_status,
            raw_payload=payload,
            created_at=clock.now(),
        )
    )


def _set_status(session: Session, payment: Payment, target: str, event_type: str) -> None:
    _record(session, payment, event_type, payment.status, target)
    payment.status = target
    payment.updated_at = clock.now()


def _post(
    session: Session,
    entries: list[ledger.Entry],
    *,
    payment_id: uuid.UUID | None,
    booking_id: uuid.UUID,
    ref: str,
) -> None:
    now = clock.now()
    for entry in entries:
        session.add(
            LedgerEntry(
                payment_id=payment_id,
                booking_id=booking_id,
                account=entry.account,
                entry_type=entry.entry_type,
                amount_paise=entry.amount_paise,
                ref=ref,
                created_at=now,
            )
        )


def _refund_total(session: Session, original_id: uuid.UUID, *, paid_only: bool) -> int:
    """Refunds of a payment: paid out only, or everything not failed (paid or on its way)."""
    conditions: list[ColumnElement[bool]] = [
        Payment.original_payment_id == original_id,
        Payment.payment_type == "REFUND",
    ]
    conditions.append(Payment.status == "REFUNDED" if paid_only else Payment.status != "FAILED")
    total = session.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(*conditions)
    )
    return int(total or 0)


def _booking_payment(
    session: Session, booking_id: uuid.UUID, *, lock: bool = False
) -> Payment | None:
    statement = select(Payment).where(
        Payment.booking_id == booking_id, Payment.payment_type == "BOOKING"
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return session.execute(statement).scalar_one_or_none()


# ---------- responses ----------


def _responses(session: Session, payments: list[Payment]) -> list[PaymentResponse]:
    originals = [payment.id for payment in payments if payment.payment_type != "REFUND"]
    refunded: dict[uuid.UUID, int] = {}
    if originals:
        rows = session.execute(
            select(Payment.original_payment_id, func.sum(Payment.amount_paise))
            .where(Payment.original_payment_id.in_(originals), Payment.status == "REFUNDED")
            .group_by(Payment.original_payment_id)
        ).all()
        refunded = {row[0]: int(row[1]) for row in rows if row[0] is not None}
    return [
        PaymentResponse(
            id=payment.id,
            booking_id=payment.booking_id,
            payment_type=payment.payment_type,
            status=payment.status,
            amount_paise=payment.amount_paise,
            currency=payment.currency,
            provider=payment.provider,
            original_payment_id=payment.original_payment_id,
            refunded_paise=refunded.get(payment.id, 0),
            reason=payment.reason,
            failure_reason=payment.failure_reason,
            collection_status=_collection_status(payment),
            retry_count=payment.retry_count,
            next_retry_at=payment.next_retry_at if payment.payment_type == "PENALTY" else None,
            created_at=payment.created_at,
            updated_at=payment.updated_at,
        )
        for payment in payments
    ]


def _collection_status(payment: Payment) -> CollectionStatus | None:
    if payment.payment_type != "PENALTY":
        return None
    if payment.status == "CAPTURED":
        return "COLLECTED"
    if payment.status == "WAIVED":
        return "WAIVED"
    return "PENDING_COLLECTION"


# ---------- opening a booking's payment (spec 10 step 5) ----------


def open_booking_payment(
    session: Session,
    *,
    provider: str,
    payment_id: uuid.UUID,
    booking_id: uuid.UUID,
    user_id: uuid.UUID,
    amount_paise: int,
    currency: str,
) -> None:
    """The booking's payment, `CREATED` in the booking's own transaction, with the id the
    booking row already carries. Its idempotency key (`booking:<id>`) is also what the
    provider sees, so an intent is never created twice."""
    now = clock.now()
    payment = Payment(
        id=payment_id,
        booking_id=booking_id,
        user_id=user_id,
        amount_paise=amount_paise,
        currency=currency,
        payment_type="BOOKING",
        provider=provider,
        status="CREATED",
        idempotency_key=f"booking:{booking_id}",
        created_at=now,
        updated_at=now,
    )
    session.add(payment)
    session.flush()
    _record(session, payment, "created", None, "CREATED")


# ---------- intents (PAY-F1/F2) ----------


def _intent(
    payment: Payment, terms: booking_service.PaymentTerms, mock_gateway: bool
) -> PaymentIntentResponse:
    return PaymentIntentResponse(
        payment_id=payment.id,
        booking_id=payment.booking_id,
        status=payment.status,
        amount_paise=payment.amount_paise,
        currency=payment.currency,
        provider=payment.provider,
        provider_transaction_id=payment.provider_transaction_id,
        checkout_url=payment.checkout_url,
        reserved_until=terms.reserved_until if terms.status == "PENDING" else None,
        mock_gateway=mock_gateway and payment.provider == "mock",
    )


def create_intent(
    session: Session,
    principal: Principal,
    provider: PaymentProvider,
    booking_id: uuid.UUID,
    *,
    mock_gateway: bool,
) -> PaymentIntentResponse:
    """Start paying the caller's booking, or return the payment already started. A booking
    that is already paid returns its payment; one whose hold has ended cannot be paid."""
    terms = booking_service.payment_terms(session, booking_id)
    if terms.user_id != principal.user_id:
        raise AppError("NOT_FOUND", "That booking does not exist.", 404)
    payment = _booking_payment(session, booking_id)
    if payment is None:
        raise _not_payable(terms.status)
    if payment.status not in {"CREATED", "PENDING"}:  # paid, or failed: the page shows it
        response = _intent(payment, terms, mock_gateway)
        session.rollback()
        return response
    if (
        terms.status != "PENDING"
        or terms.reserved_until is None
        or terms.reserved_until <= clock.now()
    ):
        raise _not_payable(terms.status)
    if payment.status == "PENDING":
        response = _intent(payment, terms, mock_gateway)
        session.rollback()
        return response

    payment_id, key = payment.id, payment.idempotency_key
    amount, currency = payment.amount_paise, payment.currency
    session.rollback()  # no transaction while the provider works (spec 16.2)
    try:
        intent = provider.create_intent(
            amount_paise=amount,
            currency=currency,
            reference=str(booking_id),
            idempotency_key=key,
            metadata={"booking_id": str(booking_id), "payment_id": str(payment_id)},
        )
    except ProviderError:
        log.warning("payment.intent_failed", payment_id=str(payment_id), provider=provider.name)
        raise provider_unavailable() from None
    locked = _lock(session, payment_id)
    if locked is None:  # payments are never deleted
        raise RuntimeError(f"payment {payment_id} disappeared")
    if locked.status == "CREATED":
        locked.provider_transaction_id = intent.provider_transaction_id
        locked.checkout_url = intent.checkout_url
        _set_status(session, locked, "PENDING", "intent_created")
    response = _intent(locked, terms, mock_gateway)
    session.commit()
    log.info("payment.intent_created", payment_id=str(payment_id), provider=provider.name)
    return response


# ---------- webhooks (spec 11.3, PAY-R1..R4) ----------


def _target(payment: Payment, event: ProviderEvent) -> tuple[str | None, str | None]:
    """The status the event moves the payment to, or None; and an anomaly to record."""
    if payment.payment_type == "REFUND" or event.type == "refunded":
        return None, None  # recorded only: refunds settle from the provider's answer (D49)
    if event.amount_paise != payment.amount_paise or event.currency != payment.currency:
        return None, "AMOUNT_MISMATCH"
    target = EVENT_STATUS[event.type]
    if target == payment.status:
        return None, None
    if target not in TRANSITIONS[payment.status]:
        return None, "OUT_OF_ORDER"
    return target, None


def handle_webhook(
    session: Session,
    provider: PaymentProvider,
    headers: dict[str, str],
    body: bytes,
    *,
    policy: PaymentPolicy,
) -> WebhookResult:
    """Verify, de-duplicate and apply one provider event in one transaction."""
    try:
        event = provider.verify_webhook(headers=headers, body=body)
    except InvalidSignature:
        PAYMENT_WEBHOOKS.labels(provider.name, "rejected").inc()
        log.warning("payment.webhook_rejected", provider=provider.name, reason="signature")
        raise AppError("INVALID_SIGNATURE", "The webhook signature is not valid.", 401) from None
    except InvalidPayload:
        PAYMENT_WEBHOOKS.labels(provider.name, "rejected").inc()
        log.warning("payment.webhook_rejected", provider=provider.name, reason="payload")
        raise AppError("VALIDATION_ERROR", "The webhook body is not a valid event.", 400) from None

    payment = session.execute(
        select(Payment)
        .where(
            Payment.provider == provider.name,
            Payment.provider_transaction_id == event.provider_transaction_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if payment is None:  # 404, so the provider delivers it again later
        session.rollback()
        PAYMENT_WEBHOOKS.labels(provider.name, "unknown").inc()
        log.warning("payment.webhook_unknown_transaction", provider=provider.name)
        raise AppError("NOT_FOUND", "No payment has that transaction id.", 404)

    current = payment.status
    target, anomaly = _target(payment, event)
    stored = session.execute(
        pg_insert(PaymentEvent)
        .values(
            payment_id=payment.id,
            provider=provider.name,
            provider_event_id=event.provider_event_id,
            event_type=event.type,
            from_status=current,
            to_status=target or current,
            raw_payload=event.payload,
            anomaly=anomaly,
            created_at=clock.now(),
        )
        .on_conflict_do_nothing(constraint="uq_payment_events_provider_event")
        .returning(PaymentEvent.id)
    ).scalar_one_or_none()
    payment_id = payment.id
    if stored is None:  # the same event again (PAY-R2/R3)
        session.rollback()
        PAYMENT_WEBHOOKS.labels(provider.name, "duplicate").inc()
        log.info("payment.webhook_duplicate", payment_id=str(payment_id), type=event.type)
        return WebhookResult("duplicate", payment_id, settle=False)
    if target is None:
        session.commit()
        PAYMENT_WEBHOOKS.labels(provider.name, "anomaly" if anomaly else "ignored").inc()
        log.info(
            "payment.webhook_ignored",
            payment_id=str(payment_id),
            type=event.type,
            status=current,
            anomaly=anomaly,
        )
        return WebhookResult("ignored", payment_id, settle=False)

    payment.status = target
    payment.updated_at = clock.now()
    settle = _apply(session, payment, target, event, policy)
    session.commit()
    PAYMENT_WEBHOOKS.labels(provider.name, "applied").inc()
    log.info("payment.status_changed", payment_id=str(payment_id), from_=current, to=target)
    return WebhookResult("applied", payment_id, settle=settle)


def _ids(payment: Payment) -> dict[str, Any]:
    return {
        "payment_id": str(payment.id),
        "booking_id": str(payment.booking_id),
        "user_id": str(payment.user_id),
        "amount_paise": payment.amount_paise,
    }


def _apply(
    session: Session, payment: Payment, target: str, event: ProviderEvent, policy: PaymentPolicy
) -> bool:
    """What a new status means; True when the booking should now be confirmed (BOOK-R4)."""
    if payment.payment_type != "BOOKING":
        return False
    now = clock.now()
    if target == "CAPTURED":
        terms = booking_service.payment_terms(session, payment.booking_id)
        _post(
            session,
            ledger.capture(payment.amount_paise, terms.commission_bps, terms.host_id),
            payment_id=payment.id,
            booking_id=payment.booking_id,
            ref="capture",
        )
        outbox.publish(session, PAYMENT_CAPTURED, _ids(payment))
        PAYMENTS_SETTLED.labels("BOOKING", "CAPTURED").inc()
        payment.next_retry_at = now + SETTLE_GRACE
        return True
    if target == "AUTHORIZED" and policy == "authorize_then_capture":
        outbox.publish(session, PAYMENT_AUTHORIZED, _ids(payment))
        payment.next_retry_at = now + SETTLE_GRACE
        return True
    if target == "FAILED":
        payment.failure_reason = event.failure_reason or "failed"
        booking_service.fail_from_payment(session, payment.booking_id)  # frees the space
        outbox.publish(session, PAYMENT_FAILED, _ids(payment))
        PAYMENTS_SETTLED.labels("BOOKING", "FAILED").inc()
    return False


# ---------- confirming the booking (spec 11.3 steps 6-7, PAY-R4) ----------


def _settle(session: Session, payment: Payment) -> Payment | None:
    """Confirm the payment's booking (idempotent); when it can no longer be had, request a
    full refund, which is returned. In the caller's transaction, `payment` locked."""
    outcome = booking_service.confirm_from_payment(session, payment.booking_id, payment.id)
    refund: Payment | None = None
    if outcome == "not_available" and payment.status in REFUNDABLE:
        remaining = payment.amount_paise - _refund_total(session, payment.id, paid_only=False)
        if remaining > 0:
            refund = _request_refund(
                session,
                payment,
                remaining,
                reason="booking_unavailable",
                key=f"refund:unavailable:{payment.id}",
            )
    # Not captured yet (authorize_then_capture): nothing to return; settled again on capture.
    _record(session, payment, f"booking_{outcome}", payment.status, payment.status)
    payment.next_retry_at = None
    log.info("payment.settled", payment_id=str(payment.id), outcome=outcome)
    return refund


def settle_now(session: Session, provider: PaymentProvider, payment_id: uuid.UUID) -> None:
    """Right after a webhook's commit: confirm the booking, and pay out any refund."""
    payment = _lock(session, payment_id)
    if payment is None or payment.next_retry_at is None:  # already settled
        session.rollback()
        return
    refund = _settle(session, payment)
    refund_id = refund.id if refund is not None else None
    session.commit()
    if refund_id is not None:
        pay_refund(session, provider, refund_id)


def settle_from_event(session: Session, payment_id: uuid.UUID) -> None:
    """The `payment.captured` / `payment.authorized` outbox handler: the retry when the
    webhook request could not confirm the booking. No commit (the dispatcher commits)."""
    payment = _lock(session, payment_id)
    if payment is not None and payment.next_retry_at is not None:
        _settle(session, payment)


def reconcile(session: Session, *, batch: int = 100) -> int:
    """The reconciliation job (spec 11.3 step 7): payments that reached capture (or
    authorization) some time ago and whose booking is still not settled."""
    due = session.execute(
        select(Payment)
        .where(Payment.payment_type == "BOOKING", Payment.next_retry_at <= clock.now())
        .order_by(Payment.next_retry_at, Payment.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    count = 0
    for payment in list(due):
        try:
            with session.begin_nested():
                _settle(session, payment)
        except Exception:  # one bad row must not stop the others
            log.exception("payment.reconcile_failed", payment_id=str(payment.id))
            payment.next_retry_at = clock.now() + RECONCILE_RETRY
            continue
        count += 1
    if count:
        log.info("payment.reconciled", count=count)
    return count


# ---------- refunds (spec 11.4, PAY-F6, PAY-R5) ----------


def _request_refund(
    session: Session, original: Payment, amount_paise: int, *, reason: str, key: str
) -> Payment:
    """A REFUND payment for `amount_paise` of `original` (locked by the caller), paid out
    later. Never more than was captured, counting refunds already requested (PAY-R5). The
    same key returns the refund already requested."""
    existing = session.execute(
        select(Payment).where(Payment.idempotency_key == key)
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    if original.payment_type != "BOOKING":
        raise AppError("VALIDATION_ERROR", "Only booking payments can be refunded.", 422)
    if original.status not in REFUNDABLE:
        raise AppError(
            "INVALID_TRANSITION",
            "Only a captured payment can be refunded.",
            409,
            {"status": original.status},
        )
    committed = _refund_total(session, original.id, paid_only=False)
    if committed + amount_paise > original.amount_paise:
        raise AppError(
            "REFUND_EXCEEDS_CAPTURED",
            "Refunds cannot add up to more than the amount captured.",
            409,
            {
                "captured_paise": original.amount_paise,
                "already_refunded_paise": committed,
                "requested_paise": amount_paise,
            },
        )
    now = clock.now()
    refund = Payment(
        id=uuid.uuid4(),
        booking_id=original.booking_id,
        user_id=original.user_id,
        amount_paise=amount_paise,
        currency=original.currency,
        payment_type="REFUND",
        provider=original.provider,
        status="CREATED",
        idempotency_key=key,
        original_payment_id=original.id,
        reason=reason,
        next_retry_at=now,  # due at once
        created_at=now,
        updated_at=now,
    )
    session.add(refund)
    session.flush()
    _record(session, refund, "refund_requested", None, "CREATED", payload={"reason": reason})
    log.info("payment.refund_requested", refund_id=str(refund.id), reason=reason)
    return refund


def refund_cancelled_booking(
    session: Session, booking_id: uuid.UUID, refund_paise: int
) -> Payment | None:
    """The `booking.cancelled` handler: request the refund the booking's policy allows
    (BOOK-R7; LIST-R4 cancellations refund in full). Idempotent. No commit."""
    if refund_paise <= 0:
        return None
    payment = _booking_payment(session, booking_id, lock=True)
    if payment is None or payment.status not in REFUNDABLE:
        log.warning("payment.refund_skipped", booking_id=str(booking_id), reason="not_captured")
        return None
    remaining = payment.amount_paise - _refund_total(session, payment.id, paid_only=False)
    amount = min(refund_paise, remaining)
    if amount <= 0:
        return None
    return _request_refund(
        session, payment, amount, reason="booking_cancelled", key=f"refund:cancel:{booking_id}"
    )


@dataclass(frozen=True)
class _Claim:
    refund_id: uuid.UUID
    provider_transaction_id: str
    amount_paise: int
    idempotency_key: str


def _claim_refunds(
    session: Session, *, only: uuid.UUID | None = None, batch: int = 20
) -> list[_Claim]:
    """Take due refunds for this worker (a lease, so a refund whose worker dies is retried
    later), and commit: the provider is called with no transaction open."""
    now = clock.now()
    statement = select(Payment).where(
        Payment.payment_type == "REFUND",
        Payment.status.in_(("CREATED", "PENDING")),
        Payment.next_retry_at <= now,
    )
    if only is not None:
        statement = statement.where(Payment.id == only)
    refunds = session.execute(
        statement.order_by(Payment.next_retry_at, Payment.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    claims: list[_Claim] = []
    for refund in list(refunds):
        original = session.get(Payment, refund.original_payment_id)
        if original is None or original.provider_transaction_id is None:
            raise RuntimeError(f"refund {refund.id} has no captured original")
        if refund.status == "CREATED":
            _set_status(session, refund, "PENDING", "refund_started")
        refund.retry_count += 1
        refund.next_retry_at = now + REFUND_LEASE
        claims.append(
            _Claim(
                refund.id,
                original.provider_transaction_id,
                refund.amount_paise,
                refund.idempotency_key,
            )
        )
    session.commit()
    return claims


def _pay(session: Session, provider: PaymentProvider, claim: _Claim) -> bool:
    try:
        result = provider.refund(
            provider_transaction_id=claim.provider_transaction_id,
            amount_paise=claim.amount_paise,
            idempotency_key=claim.idempotency_key,
        )
    except ProviderError:
        result = None
    refund = _lock(session, claim.refund_id)
    if refund is None or refund.status != "PENDING":  # finished elsewhere meanwhile
        session.rollback()
        return False
    if result is None:
        if refund.retry_count >= MAX_REFUND_ATTEMPTS:
            refund.failure_reason = "provider_unavailable"
            refund.next_retry_at = None
            _set_status(session, refund, "FAILED", "refund_failed")
            PAYMENTS_SETTLED.labels("REFUND", "FAILED").inc()
            log.error("payment.refund_failed", refund_id=str(refund.id))  # an admin must act
            release_due_booking(session, refund.booking_id)  # a kept share (D75)
        else:
            refund.next_retry_at = clock.now() + backoff(refund.retry_count, base_seconds=30)
            _record(session, refund, "refund_retry_scheduled", "PENDING", "PENDING")
            log.warning(
                "payment.refund_retry", refund_id=str(refund.id), attempt=refund.retry_count
            )
        session.commit()
        return False
    _complete_refund(session, refund, result.provider_refund_id)
    session.commit()
    return True


def _complete_refund(session: Session, refund: Payment, provider_refund_id: str) -> None:
    """The provider returned the money: the refund is REFUNDED, the original is partly or
    fully refunded, and the ledger takes it back from the host and the commission."""
    original = _lock(session, refund.original_payment_id) if refund.original_payment_id else None
    if original is None:
        raise RuntimeError(f"refund {refund.id} has no original")
    refunded_before = _refund_total(session, original.id, paid_only=True)
    refund.provider_transaction_id = provider_refund_id
    refund.next_retry_at = None
    _set_status(session, refund, "REFUNDED", "refund_succeeded")
    refunded = refunded_before + refund.amount_paise
    target = "REFUNDED" if refunded >= original.amount_paise else "PARTIALLY_REFUNDED"
    if target != original.status:
        _set_status(session, original, target, "refunded")
    terms = booking_service.payment_terms(session, original.booking_id)
    _post(
        session,
        ledger.refund(
            amount_paise=original.amount_paise,
            commission_bps=terms.commission_bps,
            refunded_before_paise=refunded_before,
            refund_paise=refund.amount_paise,
            host_id=terms.host_id,
            completed=_released(session, original.booking_id),
        ),
        payment_id=refund.id,
        booking_id=original.booking_id,
        ref="refund",
    )
    outbox.publish(
        session,
        PAYMENT_REFUNDED,
        {**_ids(refund), "original_payment_id": str(original.id)},
    )
    PAYMENTS_SETTLED.labels("REFUND", "REFUNDED").inc()
    log.info("payment.refunded", refund_id=str(refund.id), original_status=original.status)
    release_due_booking(session, original.booking_id)  # a cancelled booking's kept share (D75)


def _released(session: Session, booking_id: uuid.UUID) -> bool:
    """Whether the booking's earnings moved from HOST_PENDING to HOST_AVAILABLE."""
    return (
        session.scalar(
            select(LedgerEntry.id)
            .where(LedgerEntry.booking_id == booking_id, LedgerEntry.entry_type == "RELEASE")
            .limit(1)
        )
        is not None
    )


def release_completed_booking(session: Session, booking_id: uuid.UUID) -> int:
    """`booking.completed` handler (spec 8.12): what the host still has pending for the
    booking becomes available for payout. Idempotent, in the dispatcher's transaction; the
    payment's lock orders it with refunds, which then come from HOST_AVAILABLE. Returns the
    amount released. While the booking has an open dispute nothing is released (spec 8.15);
    settling the dispute releases it (`dispute_resolved`)."""
    payment = session.scalar(
        select(Payment)
        .where(Payment.booking_id == booking_id, Payment.payment_type == "BOOKING")
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if payment is None or _released(session, booking_id):
        return 0
    if dispute_service.has_open_dispute(session, booking_id):
        log.info("payment.earnings_held", booking_id=str(booking_id), reason="open_dispute")
        return 0
    terms = booking_service.payment_terms(session, booking_id)
    pending = (
        session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount_paise), 0)).where(
                LedgerEntry.booking_id == booking_id,
                LedgerEntry.account == ledger.host_pending(terms.host_id),
            )
        )
        or 0
    )
    entries = ledger.release(int(pending), terms.host_id)
    if not entries:
        return 0
    _post(session, entries, payment_id=payment.id, booking_id=booking_id, ref="release")
    _record(session, payment, "earnings_released", payment.status, payment.status)
    log.info("payment.earnings_released", booking_id=str(booking_id), amount_paise=int(pending))
    return int(pending)


def _refund_in_flight(session: Session, payment_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            select(Payment.id)
            .where(
                Payment.original_payment_id == payment_id,
                Payment.payment_type == "REFUND",
                Payment.status.in_(("CREATED", "PENDING")),
            )
            .limit(1)
        )
        is not None
    )


def release_due_booking(session: Session, booking_id: uuid.UUID) -> int:
    """Release the host's earnings for a booking that is due (DECISIONS D75): a completed one
    (as on `booking.completed`), or one that ended without a stay, cancelled with a share kept
    or a no-show, once no refund of it is still on its way (paid, or failed for good). Never
    while a dispute is open. Idempotent, in the caller's transaction; returns the amount."""
    terms = booking_service.payment_terms(session, booking_id)
    if terms.status != "COMPLETED":
        if not (terms.status == "CANCELLED" or terms.no_show):
            return 0
        payment = _booking_payment(session, booking_id, lock=True)
        if payment is None or _refund_in_flight(session, payment.id):
            return 0
    return release_completed_booking(session, booking_id)


def dispute_resolved(
    session: Session, booking_id: uuid.UUID, dispute_id: uuid.UUID, refund_paise: int
) -> Payment | None:
    """The `dispute.resolved` handler (spec 8.15): request the refund the admin granted
    (capped at what is still refundable; key `refund:dispute:{dispute_id}`, so a replayed
    event asks once), then release the host's earnings if the booking is completed and nothing
    else holds them. Idempotent. No commit."""
    refund = None
    if refund_paise > 0:
        payment = _booking_payment(session, booking_id, lock=True)
        if payment is None or payment.status not in REFUNDABLE:
            log.warning("payment.refund_skipped", booking_id=str(booking_id), reason="not_captured")
        else:
            remaining = payment.amount_paise - _refund_total(session, payment.id, paid_only=False)
            amount = min(refund_paise, remaining)
            if amount > 0:
                refund = _request_refund(
                    session,
                    payment,
                    amount,
                    reason="dispute_resolved",
                    key=f"refund:dispute:{dispute_id}",
                )
    release_due_booking(session, booking_id)
    return refund


def pay_refund(session: Session, provider: PaymentProvider, refund_id: uuid.UUID) -> bool:
    """Pay one refund out now (after the request that created it committed). If the provider
    fails, the refund job retries it."""
    claims = _claim_refunds(session, only=refund_id, batch=1)
    return bool(claims) and _pay(session, provider, claims[0])


def process_refunds(session: Session, provider: PaymentProvider, *, batch: int = 20) -> int:
    """The refund job: pay out due refunds. Commits as it goes (claim, then one transaction
    per provider answer), so no transaction is open while the provider works."""
    return sum(_pay(session, provider, claim) for claim in _claim_refunds(session, batch=batch))


def admin_refund(
    session: Session,
    principal: Principal,
    provider: PaymentProvider,
    payment_id: uuid.UUID,
    data: AdminRefundRequest,
    idempotency_key: str | None,
    meta: RequestMeta,
    idempotency_cache: IdempotencyCache | None = None,
) -> CreatedRefund:
    """ADMIN-F6: refund part or all of a payment, audited. `Idempotency-Key` required.
    `idempotency_cache`: the Redis fast path for retries (spec 13)."""
    key = idempotency.check_key(idempotency_key)
    scope = f"{REFUND_SCOPE}:{principal.user_id}"
    request_hash = idempotency.fingerprint(
        {"payment_id": str(payment_id), **data.model_dump(mode="json")}
    )
    stored = idempotency.begin(session, scope, key, request_hash, cache=idempotency_cache)
    if stored is not None:
        session.rollback()
        return CreatedRefund(stored.status_code, stored.body, replayed=True)
    original = _lock(session, payment_id)
    if original is None or original.payment_type == "REFUND":
        raise _not_found()
    refund = _request_refund(
        session,
        original,
        data.amount_paise,
        reason=data.reason,
        key=f"refund:admin:{principal.user_id}:{key}",
    )
    audit.record(
        session,
        action="payment.refund",
        entity_type="payment",
        entity_id=original.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before={"status": original.status},
        after={
            "refund_id": str(refund.id),
            "amount_paise": data.amount_paise,
            "reason": data.reason,
        },
    )
    refund_id = refund.id
    idempotency.finish(
        session, scope, key, 201, _responses(session, [refund])[0].model_dump(mode="json")
    )
    session.commit()
    pay_refund(session, provider, refund_id)
    # Store the refund as it now stands, so a retry with the key gets this same answer.
    refund_now = session.get(Payment, refund_id, populate_existing=True)
    if refund_now is None:
        raise RuntimeError(f"refund {refund_id} disappeared")
    body = _responses(session, [refund_now])[0].model_dump(mode="json")
    idempotency.finish(session, scope, key, 201, body, cache=idempotency_cache)
    session.commit()
    return CreatedRefund(201, body, replayed=False)


# ---------- admin lookup (ADMIN-F5) ----------


def _admin_payments(session: Session, payments: list[Payment]) -> list[AdminPayment]:
    return [
        AdminPayment(
            **response.model_dump(),
            user_id=payment.user_id,
            provider_transaction_id=payment.provider_transaction_id,
        )
        for payment, response in zip(payments, _responses(session, payments), strict=True)
    ]


def admin_list_payments(
    session: Session,
    booking_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    status: str | None,
    payment_type: str | None,
    limit: int,
    offset: int,
) -> AdminPaymentPage:
    conditions: list[ColumnElement[bool]] = []
    if booking_id is not None:
        conditions.append(Payment.booking_id == booking_id)
    if user_id is not None:
        conditions.append(Payment.user_id == user_id)
    if status is not None:
        conditions.append(Payment.status == status)
    if payment_type is not None:
        conditions.append(Payment.payment_type == payment_type)
    total = session.scalar(select(func.count()).select_from(Payment).where(*conditions)) or 0
    payments = list(
        session.execute(
            select(Payment)
            .where(*conditions)
            .order_by(Payment.created_at.desc(), Payment.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return AdminPaymentPage(
        items=_admin_payments(session, payments), limit=limit, offset=offset, total=total
    )


def admin_get_payment(session: Session, payment_id: uuid.UUID) -> AdminPaymentDetail:
    payment = session.get(Payment, payment_id)
    if payment is None:
        raise _not_found()
    events = session.execute(
        select(PaymentEvent).where(PaymentEvent.payment_id == payment_id).order_by(PaymentEvent.id)
    ).scalars()
    entries = session.execute(
        select(LedgerEntry).where(LedgerEntry.payment_id == payment_id).order_by(LedgerEntry.id)
    ).scalars()
    return AdminPaymentDetail(
        **_admin_payments(session, [payment])[0].model_dump(),
        events=[
            PaymentEventView(
                event_type=event.event_type,
                from_status=event.from_status,
                to_status=event.to_status,
                anomaly=event.anomaly,
                at=event.created_at,
            )
            for event in events
        ],
        ledger=[
            LedgerEntryView(
                account=entry.account,
                entry_type=entry.entry_type,
                amount_paise=entry.amount_paise,
                ref=entry.ref,
                at=entry.created_at,
            )
            for entry in entries
        ],
    )


# ---------- host earnings, read from the ledger (spec 8.12, for the Earnings module) ----------


@dataclass(frozen=True)
class LedgerFigures:
    """Money of one booking, or of several added up (spec 8.12, EARN-F1..F5). The host's net
    is gross - commission - refunds + penalty_share."""

    gross_paise: int = 0  # booking payments captured
    commission_paise: int = 0  # commission kept, after refunds gave some of it back
    refunds_paise: int = 0  # refunded to drivers
    penalty_share_paise: int = 0  # the host's share of late fees

    @property
    def net_paise(self) -> int:
        return (
            self.gross_paise - self.commission_paise - self.refunds_paise + self.penalty_share_paise
        )

    def __add__(self, other: "LedgerFigures") -> "LedgerFigures":
        return LedgerFigures(
            self.gross_paise + other.gross_paise,
            self.commission_paise + other.commission_paise,
            self.refunds_paise + other.refunds_paise,
            self.penalty_share_paise + other.penalty_share_paise,
        )

    def __sub__(self, other: "LedgerFigures") -> "LedgerFigures":
        return LedgerFigures(
            self.gross_paise - other.gross_paise,
            self.commission_paise - other.commission_paise,
            self.refunds_paise - other.refunds_paise,
            self.penalty_share_paise - other.penalty_share_paise,
        )


@dataclass(frozen=True)
class Balances:
    """Where a host's money is (spec 8.12): pending (booking not completed, or held by a
    dispute), available (payable), paid."""

    pending_paise: int = 0
    available_paise: int = 0
    paid_paise: int = 0


def _total(condition: ColumnElement[bool], *, negate: bool = False) -> Any:
    amount = func.coalesce(func.sum(LedgerEntry.amount_paise).filter(condition), 0)
    return -amount if negate else amount


def _figure_columns() -> list[Any]:
    return [
        _total(LedgerEntry.entry_type.in_(("CAPTURE", "COMMISSION"))),
        _total(LedgerEntry.account == ledger.PLATFORM_COMMISSION),
        _total(LedgerEntry.entry_type == "REFUND", negate=True),
        _total(
            (LedgerEntry.entry_type == "PENALTY") & (LedgerEntry.account != ledger.PLATFORM_PENALTY)
        ),
    ]


def _figures(row: Any) -> LedgerFigures:
    return LedgerFigures(int(row[0]), int(row[1]), int(row[2]), int(row[3]))


def _balance_columns(host_id: uuid.UUID) -> list[Any]:
    return [
        _total(LedgerEntry.account == ledger.host_pending(host_id)),
        _total(LedgerEntry.account == ledger.host_available(host_id)),
        _total(LedgerEntry.account == ledger.host_paid(host_id)),
    ]


def _host_accounts(host_id: uuid.UUID) -> list[str]:
    return [ledger.host_pending(host_id), ledger.host_available(host_id), ledger.host_paid(host_id)]


def _of_host(host_id: uuid.UUID) -> ColumnElement[bool]:
    """Entries of the host's bookings: their host accounts and the platform's share."""
    bookings = (
        select(LedgerEntry.booking_id)
        .where(LedgerEntry.account.in_(_host_accounts(host_id)))
        .distinct()
        .scalar_subquery()
    )
    return LedgerEntry.booking_id.in_(bookings)


def _within(start: datetime, end: datetime) -> list[ColumnElement[bool]]:
    return [LedgerEntry.created_at >= start, LedgerEntry.created_at < end]


def host_figures(
    session: Session, host_id: uuid.UUID, start: datetime, end: datetime
) -> LedgerFigures:
    """The host's money recorded in [start, end) (EARN-F1, F3..F5)."""
    row = session.execute(
        select(*_figure_columns()).where(_of_host(host_id), *_within(start, end))
    ).one()
    return _figures(row)


def host_booking_figures(
    session: Session, host_id: uuid.UUID, start: datetime, end: datetime, limit: int, offset: int
) -> tuple[list[tuple[uuid.UUID, LedgerFigures]], int]:
    """EARN-F2: the same per booking, latest activity first; and how many bookings."""
    conditions = [_of_host(host_id), *_within(start, end)]
    total = session.scalar(
        select(func.count(func.distinct(LedgerEntry.booking_id))).where(*conditions)
    )
    rows = session.execute(
        select(LedgerEntry.booking_id, *_figure_columns())
        .where(*conditions)
        .group_by(LedgerEntry.booking_id)
        .order_by(func.max(LedgerEntry.id).desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [(row[0], _figures(row[1:])) for row in rows], int(total or 0)


def booking_figures(
    session: Session, booking_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, LedgerFigures]:
    """Each booking's money over its whole life (payout breakdowns, EARN-R3)."""
    if not booking_ids:
        return {}
    rows = session.execute(
        select(LedgerEntry.booking_id, *_figure_columns())
        .where(LedgerEntry.booking_id.in_(list(booking_ids)))
        .group_by(LedgerEntry.booking_id)
    ).all()
    return {row[0]: _figures(row[1:]) for row in rows}


def host_balances(session: Session, host_id: uuid.UUID) -> Balances:
    row = session.execute(
        select(*_balance_columns(host_id)).where(LedgerEntry.account.in_(_host_accounts(host_id)))
    ).one()
    return Balances(int(row[0]), int(row[1]), int(row[2]))


def balances_by_booking(
    session: Session, host_id: uuid.UUID, booking_ids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, Balances]:
    """The host's balances per booking: of `booking_ids`, or of every booking with money still
    pending or available."""
    statement = select(LedgerEntry.booking_id, *_balance_columns(host_id)).where(
        LedgerEntry.account.in_(_host_accounts(host_id))
    )
    if booking_ids is not None:
        if not booking_ids:
            return {}
        statement = statement.where(LedgerEntry.booking_id.in_(list(booking_ids)))
    rows = session.execute(statement.group_by(LedgerEntry.booking_id)).all()
    found = {row[0]: Balances(int(row[1]), int(row[2]), int(row[3])) for row in rows}
    if booking_ids is not None:
        return found
    return {
        booking: balance
        for booking, balance in found.items()
        if balance.pending_paise or balance.available_paise
    }


def hosts_with_available_money(session: Session) -> list[uuid.UUID]:
    """Hosts whose HOST_AVAILABLE balance is above zero: the payout job's candidates."""
    prefix = ledger.host_available(uuid.UUID(int=0)).split(":")[0] + ":"
    rows = session.execute(
        select(LedgerEntry.account)
        .where(LedgerEntry.account.startswith(prefix))
        .group_by(LedgerEntry.account)
        .having(func.sum(LedgerEntry.amount_paise) > 0)
        .order_by(LedgerEntry.account)
    ).scalars()
    return [uuid.UUID(account.removeprefix(prefix)) for account in rows]


def record_payout(
    session: Session, host_id: uuid.UUID, payout_id: uuid.UUID, amounts: Mapping[uuid.UUID, int]
) -> None:
    """A payout the provider sent: each booking's amount moves from HOST_AVAILABLE to
    HOST_PAID (spec 8.12; a negative amount nets a refund taken after an earlier payout). The
    Earnings module calls this in the transaction that marks the payout COMPLETED. No commit."""
    for booking_id, amount in sorted(amounts.items()):
        _post(
            session,
            ledger.payout(amount, host_id),
            payment_id=None,
            booking_id=booking_id,
            ref=f"payout:{payout_id}",
        )
    log.info("payment.payout_recorded", payout_id=str(payout_id), bookings=len(amounts))


# ---------- late fees (spec 8.10, 11.5; PEN-F4..F7, PEN-R4..R7) ----------


def open_penalty(session: Session, booking_id: uuid.UUID, late_fee_paise: int) -> Payment | None:
    """The `booking.completed` handler, for a driver who left late: a `PENALTY` payment for
    the fee, due for collection at once. One per booking however often the event comes
    (PEN-R4: key `penalty:{booking_id}` and its unique constraint). No commit."""
    if late_fee_paise <= 0:
        return None
    key = f"penalty:{booking_id}"
    original = _booking_payment(session, booking_id)
    if original is None:  # a completed booking was always paid; never guess a provider
        log.error("payment.penalty_without_payment", booking_id=str(booking_id))
        return None
    terms = booking_service.payment_terms(session, booking_id)
    now = clock.now()
    penalty_id = session.scalar(
        pg_insert(Payment)
        .values(
            id=uuid.uuid4(),
            booking_id=booking_id,
            user_id=terms.user_id,
            amount_paise=late_fee_paise,
            currency=terms.currency,
            payment_type="PENALTY",
            provider=original.provider,
            status="CREATED",
            idempotency_key=key,
            next_retry_at=now,  # due at once
            retry_count=0,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(Payment.id)
    )
    penalty = session.execute(select(Payment).where(Payment.idempotency_key == key)).scalar_one()
    if penalty_id is not None:
        _record(session, penalty, "penalty_opened", None, "CREATED")
        log.info("payment.penalty_opened", payment_id=str(penalty.id), booking_id=str(booking_id))
    return penalty


@dataclass(frozen=True)
class _Charge:
    payment_id: uuid.UUID
    booking_id: uuid.UUID
    user_id: uuid.UUID
    amount_paise: int
    currency: str
    idempotency_key: str


def _claim_penalties(
    session: Session, *, only: uuid.UUID | None = None, batch: int = 20
) -> list[_Charge]:
    """Take due late fees for this worker (a lease) and commit: the provider is called with no
    transaction open. A fee still `PENDING` is one whose worker died mid-charge: it is asked
    again with the same attempt key, so the provider answers that attempt rather than
    charging twice."""
    now = clock.now()
    statement = select(Payment).where(
        Payment.payment_type == "PENALTY",
        Payment.status.in_(OWED),
        Payment.next_retry_at <= now,
    )
    if only is not None:
        statement = statement.where(Payment.id == only)
    due = session.execute(
        statement.order_by(Payment.next_retry_at, Payment.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    charges: list[_Charge] = []
    for penalty in list(due):
        if penalty.status != "PENDING":
            penalty.retry_count += 1
            _set_status(session, penalty, "PENDING", "penalty_attempt")
        penalty.next_retry_at = now + PENALTY_LEASE
        charges.append(
            _Charge(
                penalty.id,
                penalty.booking_id,
                penalty.user_id,
                penalty.amount_paise,
                penalty.currency,
                f"{penalty.idempotency_key}:{penalty.retry_count}",
            )
        )
    session.commit()
    return charges


def _charge(session: Session, provider: PaymentProvider, charge: _Charge) -> bool:
    try:
        result = provider.charge_saved_method(
            user_id=charge.user_id,
            amount_paise=charge.amount_paise,
            currency=charge.currency,
            reference=str(charge.booking_id),
            idempotency_key=charge.idempotency_key,
        )
    except ProviderError:
        result = None
    penalty = _lock(session, charge.payment_id)
    if penalty is None or penalty.status != "PENDING":  # finished elsewhere meanwhile
        session.rollback()
        return False
    if result is not None and result.status == "captured":
        _collected(session, penalty, result.provider_transaction_id)
        session.commit()
        return True
    penalty.failure_reason = (result.failure_reason if result else None) or "provider_unavailable"
    _set_status(session, penalty, "FAILED", "penalty_failed")
    final = penalty.retry_count >= MAX_PENALTY_ATTEMPTS
    if final:
        penalty.next_retry_at = None  # PEN-F7: left for an admin, still owed
        log.error("payment.penalty_needs_attention", payment_id=str(penalty.id))
    else:
        penalty.next_retry_at = clock.now() + backoff(
            penalty.retry_count,
            base_seconds=PENALTY_RETRY_BASE_SECONDS,
            max_seconds=PENALTY_RETRY_BASE_SECONDS * 8,
        )
        log.warning(
            "payment.penalty_retry", payment_id=str(penalty.id), attempt=penalty.retry_count
        )
    outbox.publish(
        session, PENALTY_FAILED, {**_ids(penalty), "attempt": penalty.retry_count, "final": final}
    )
    PAYMENTS_SETTLED.labels("PENALTY", "FAILED").inc()
    session.commit()
    return False


def _collected(session: Session, penalty: Payment, provider_transaction_id: str) -> None:
    """PEN-F5: the fee is captured and split between the host and the platform with the
    share agreed when the booking was made (PEN-R3)."""
    terms = booking_service.payment_terms(session, penalty.booking_id)
    penalty.provider_transaction_id = provider_transaction_id
    penalty.failure_reason = None
    penalty.next_retry_at = None
    _set_status(session, penalty, "CAPTURED", "penalty_captured")
    _post(
        session,
        ledger.penalty(penalty.amount_paise, terms.penalty_host_share_bps, terms.host_id),
        payment_id=penalty.id,
        booking_id=penalty.booking_id,
        ref="penalty",
    )
    outbox.publish(session, PENALTY_CHARGED, _ids(penalty))
    PAYMENTS_SETTLED.labels("PENALTY", "CAPTURED").inc()
    log.info("payment.penalty_collected", payment_id=str(penalty.id))


def collect_penalties(session: Session, provider: PaymentProvider, *, batch: int = 20) -> int:
    """The collection job (PEN-R6): charge due late fees. Commits as it goes. Returns how many
    were collected."""
    return sum(_charge(session, provider, c) for c in _claim_penalties(session, batch=batch))


def _penalty_for_admin(session: Session, payment_id: uuid.UUID) -> Payment:
    penalty = _lock(session, payment_id)
    if penalty is None or penalty.payment_type != "PENALTY":
        raise AppError("NOT_FOUND", "That late fee does not exist.", 404)
    return penalty


def _not_owed(penalty: Payment) -> AppError:
    message = {
        "CAPTURED": "This late fee has already been collected.",
        "WAIVED": "This late fee was waived.",
        "PENDING": "This late fee is being charged right now. Try again in a minute.",
    }.get(penalty.status, "This late fee cannot be changed now.")
    return AppError("INVALID_TRANSITION", message, 409, {"status": penalty.status})


def _penalty_responses(session: Session, penalties: list[Payment]) -> list[PenaltyResponse]:
    return [
        PenaltyResponse(
            **response.model_dump(),
            user_id=penalty.user_id,
            needs_attention=penalty.status == "FAILED" and penalty.next_retry_at is None,
        )
        for penalty, response in zip(penalties, _responses(session, penalties), strict=True)
    ]


def admin_retry_penalty(
    session: Session,
    principal: Principal,
    provider: PaymentProvider,
    payment_id: uuid.UUID,
    meta: RequestMeta,
) -> PenaltyResponse:
    """Spec 11.5 "manually collect": charge an owed late fee now, even after the automatic
    attempts ran out (audited). A failure leaves it owed, as before."""
    penalty = _penalty_for_admin(session, payment_id)
    if penalty.status not in {"CREATED", "FAILED"}:
        raise _not_owed(penalty)
    penalty.next_retry_at = clock.now()
    audit.record(
        session,
        action="payment.penalty_retry",
        entity_type="payment",
        entity_id=penalty.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before={"status": penalty.status, "retry_count": penalty.retry_count},
        after={"status": "PENDING"},
    )
    session.commit()
    charges = _claim_penalties(session, only=payment_id, batch=1)
    if charges:
        _charge(session, provider, charges[0])
    penalty = session.get(Payment, payment_id, populate_existing=True) or penalty
    response = _penalty_responses(session, [penalty])[0]
    session.rollback()
    return response


def waive_penalty(
    session: Session,
    principal: Principal,
    payment_id: uuid.UUID,
    data: WaivePenaltyRequest,
    meta: RequestMeta,
) -> PenaltyResponse:
    """Spec 11.5: an admin waives an owed late fee, with a reason (audited). Waiving a waived
    fee changes nothing."""
    penalty = _penalty_for_admin(session, payment_id)
    if penalty.status == "WAIVED":
        response = _penalty_responses(session, [penalty])[0]
        session.rollback()
        return response
    if penalty.status not in {"CREATED", "FAILED"}:
        raise _not_owed(penalty)
    before = {"status": penalty.status, "retry_count": penalty.retry_count}
    penalty.reason = data.reason
    penalty.next_retry_at = None
    _set_status(session, penalty, "WAIVED", "penalty_waived")
    audit.record(
        session,
        action="payment.penalty_waive",
        entity_type="payment",
        entity_id=penalty.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after={"status": "WAIVED", "reason": data.reason},
    )
    outbox.publish(session, PENALTY_WAIVED, _ids(penalty))
    response = _penalty_responses(session, [penalty])[0]
    session.commit()
    log.info("payment.penalty_waived", payment_id=str(penalty.id))
    return response


PenaltyFilter = Literal["owed", "needs_attention", "collected", "waived", "all"]


def list_penalties(session: Session, state: PenaltyFilter, limit: int, offset: int) -> PenaltyPage:
    """The admin queue of late fees (PEN-F7: owed fees are visible to admins)."""
    conditions: list[ColumnElement[bool]] = [Payment.payment_type == "PENALTY"]
    if state == "owed":
        conditions.append(Payment.status.in_(OWED))
    elif state == "needs_attention":
        conditions += [Payment.status == "FAILED", Payment.next_retry_at.is_(None)]
    elif state == "collected":
        conditions.append(Payment.status == "CAPTURED")
    elif state == "waived":
        conditions.append(Payment.status == "WAIVED")
    penalties = list(
        session.execute(
            select(Payment)
            .where(*conditions)
            .order_by(Payment.created_at.desc(), Payment.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    total = session.scalar(select(func.count()).select_from(Payment).where(*conditions)) or 0
    page = PenaltyPage(
        items=_penalty_responses(session, penalties), limit=limit, offset=offset, total=total
    )
    session.rollback()  # read-only
    return page


# ---------- reading (PAY-F4, PAY-F8) ----------


def get_payment(session: Session, principal: Principal, payment_id: uuid.UUID) -> PaymentResponse:
    payment = session.get(Payment, payment_id)
    if payment is None or (
        payment.user_id != principal.user_id and not principal.can(Capability.ADMINISTER)
    ):
        raise _not_found()
    response = _responses(session, [payment])[0]
    session.rollback()  # read-only
    return response


def list_my_payments(
    session: Session,
    principal: Principal,
    payment_type: PaymentType | None,
    status: PaymentStatus | None,
    limit: int,
    offset: int,
    booking_id: uuid.UUID | None = None,
) -> PaymentPage:
    conditions: list[ColumnElement[bool]] = [Payment.user_id == principal.user_id]
    if booking_id is not None:
        conditions.append(Payment.booking_id == booking_id)
    if payment_type is not None:
        conditions.append(Payment.payment_type == payment_type)
    if status is not None:
        conditions.append(Payment.status == status)
    payments = list(
        session.execute(
            select(Payment)
            .where(*conditions)
            .order_by(Payment.created_at.desc(), Payment.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    total = session.scalar(select(func.count()).select_from(Payment).where(*conditions)) or 0
    page = PaymentPage(items=_responses(session, payments), limit=limit, offset=offset, total=total)
    session.rollback()  # read-only
    return page


# ---------- the dev-only mock gateway (spec 11.2) ----------


def complete_mock_payment(
    session: Session, gateway: MockGateway, provider_transaction_id: str, outcome: MockOutcome
) -> MockGatewayResponse:
    """Act as the provider's payment page: report `outcome` through signed webhooks."""
    payment = session.execute(
        select(Payment).where(
            Payment.provider == "mock",
            Payment.provider_transaction_id == provider_transaction_id,
        )
    ).scalar_one_or_none()
    if payment is None:
        raise _not_found()
    amount, currency = payment.amount_paise, payment.currency
    session.rollback()  # the webhooks are separate requests
    try:
        deliveries = gateway.complete(
            provider_transaction_id=provider_transaction_id,
            amount_paise=amount,
            currency=currency,
            outcome=outcome,
        )
    except ProviderError:
        raise provider_unavailable() from None
    return MockGatewayResponse(
        outcome=outcome,
        deliveries=[
            MockGatewayDelivery(event_id=d.event_id, type=d.type, status_code=d.status_code)
            for d in deliveries
        ],
    )


# ---------- metrics (spec 20.3, for the admin summary) ----------


@dataclass(frozen=True)
class RevenueCounts:
    gmv_paise: int  # booking payments captured in the period
    commission_paise: int  # platform commission recorded in the period (after refunds)
    captured_bookings: int  # bookings whose payment was captured in the period
    penalty_paise: int  # late fees collected in the period (host and platform shares)
    platform_penalty_paise: int  # the platform's share of those
    payments_settled: int  # booking payments made in the period that succeeded or failed
    payments_failed: int  # of those, failed
    refunds: int  # bookings with a refund paid in the period
    refunded_paise: int  # refunds paid in the period


def revenue_counts(session: Session, start: datetime, end: datetime) -> RevenueCounts:
    entries = and_(LedgerEntry.created_at >= start, LedgerEntry.created_at < end)
    ledger_row = session.execute(
        select(
            _total(LedgerEntry.entry_type.in_(("CAPTURE", "COMMISSION"))),
            _total(LedgerEntry.account == ledger.PLATFORM_COMMISSION),
            func.count(func.distinct(LedgerEntry.booking_id)).filter(
                LedgerEntry.entry_type == "CAPTURE"
            ),
            _total(LedgerEntry.entry_type == "PENALTY"),
            _total(LedgerEntry.account == ledger.PLATFORM_PENALTY),
        ).where(entries)
    ).one()
    made = and_(Payment.created_at >= start, Payment.created_at < end)
    failed = Payment.status == "FAILED"
    settled = Payment.status.in_(("AUTHORIZED", *REFUNDABLE, "REFUNDED", "FAILED"))
    payments_row = session.execute(
        select(func.count().filter(settled), func.count().filter(failed)).where(
            made, Payment.payment_type == "BOOKING"
        )
    ).one()
    refunds_row = session.execute(
        select(
            func.count(func.distinct(Payment.booking_id)),
            func.coalesce(func.sum(Payment.amount_paise), 0),
        ).where(
            Payment.payment_type == "REFUND",
            Payment.status == "REFUNDED",
            Payment.updated_at >= start,
            Payment.updated_at < end,
        )
    ).one()
    return RevenueCounts(
        gmv_paise=int(ledger_row[0]),
        commission_paise=int(ledger_row[1]),
        captured_bookings=int(ledger_row[2]),
        penalty_paise=int(ledger_row[3]),
        platform_penalty_paise=int(ledger_row[4]),
        payments_settled=int(payments_row[0]),
        payments_failed=int(payments_row[1]),
        refunds=int(refunds_row[0]),
        refunded_paise=int(refunds_row[1]),
    )
