"""Earnings service (spec 8.12): the only code that writes `payouts` and `payout_items`.

Figures come from the Payment module's ledger. A payout pays a host what is available on
their eligible bookings (EARN-R1: completed, so released by the Payment module, and with no
open dispute), negative balances netted, once the total reaches `min_payout_paise`. It runs in
three steps, so no transaction is open while the provider works (spec 16.2):

1. claim (one transaction per host, under a per-host advisory lock): a `PENDING` payout and
   its items; the partial unique index allows one payout in flight per host;
2. send: the payout becomes `PROCESSING` with a lease, commit, then the provider is called
   with the idempotency key `payout:{id}`;
3. apply: `COMPLETED` with the ledger entries (Payment module) and a `payout.completed` event,
   or `FAILED` with the reason; the money stays available for the next payout.

A payout whose worker died mid-send is sent again once its lease ends, with the same key. The
worker makes payouts weekly (Mondays, 10:00 India time) and sends due ones every minute;
admins can run it at once (`POST /admin/payouts/process`, audited).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit, clock, idempotency, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.idempotency import IdempotencyCache
from app.core.logging import get_logger
from app.core.metrics import PAYOUTS
from app.core.platform_config import load_policies
from app.modules.booking import service as booking_service
from app.modules.dispute import service as dispute_service
from app.modules.earnings.models import IN_FLIGHT_CONDITION, Payout, PayoutItem
from app.modules.earnings.providers import PayoutError, PayoutProvider
from app.modules.earnings.schemas import (
    AdminPayout,
    AdminPayoutPage,
    Balances,
    BookingEarning,
    EarningsReport,
    Figures,
    MoneyState,
    PayoutItemResponse,
    PayoutPage,
    PayoutResponse,
    PayoutRun,
    PayoutStatus,
)
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service
from app.modules.payment import service as payment_service
from app.modules.payment.service import LedgerFigures

log = get_logger(__name__)

PAYOUT_COMPLETED = "payout.completed"
PAYOUT_FAILED = "payout.failed"
PROCESS_SCOPE = "earnings.process_payouts"
PAYOUT_LEASE = timedelta(minutes=10)
MAX_REPORT_DAYS = 366


# ---------- the host's view (EARN-F1..F8) ----------


def _figures(figures: LedgerFigures) -> Figures:
    return Figures(
        gross_paise=figures.gross_paise,
        commission_paise=figures.commission_paise,
        refunds_paise=figures.refunds_paise,
        penalty_share_paise=figures.penalty_share_paise,
        net_paise=figures.net_paise,
    )


def _own_host(session: Session, principal: Principal) -> uuid.UUID:
    standing = host_service.get_standing_for_user(session, principal.user_id)
    if standing is None:
        raise AppError("FORBIDDEN", "Only hosts have earnings.", 403)
    return standing.host_id


def _state(balance: payment_service.Balances | None, held: bool) -> MoneyState:
    if balance is None:
        return "NONE"
    if held and (balance.pending_paise or balance.available_paise):
        return "HELD"
    if balance.pending_paise:
        return "PENDING"
    if balance.available_paise:
        return "AVAILABLE"
    return "PAID" if balance.paid_paise else "NONE"  # NONE: nothing left (fully refunded)


def _balances(session: Session, host_id: uuid.UUID) -> Balances:
    open_balances = payment_service.balances_by_booking(session, host_id)
    disputed = dispute_service.disputed_booking_ids(session, open_balances)
    held = sum(
        balance.pending_paise + balance.available_paise
        for booking, balance in open_balances.items()
        if booking in disputed
    )
    free = [balance for booking, balance in open_balances.items() if booking not in disputed]
    return Balances(
        pending_paise=sum(balance.pending_paise for balance in free),
        held_paise=held,
        available_paise=sum(balance.available_paise for balance in free),
        paid_paise=payment_service.host_balances(session, host_id).paid_paise,
        min_payout_paise=load_policies(session).min_payout_paise,
    )


def report(
    session: Session,
    principal: Principal,
    start: datetime | None,
    end: datetime | None,
    limit: int,
    offset: int,
) -> EarningsReport:
    """`GET /hosts/me/earnings?from&to`: by default the last 30 days."""
    host_id = _own_host(session, principal)
    end = end or clock.now()
    start = start or end - timedelta(days=30)
    if start >= end or end - start > timedelta(days=MAX_REPORT_DAYS):
        raise AppError(
            "VALIDATION_ERROR",
            f"'from' must be before 'to', at most {MAX_REPORT_DAYS} days apart.",
            422,
        )
    rows, total = payment_service.host_booking_figures(session, host_id, start, end, limit, offset)
    booking_ids = [booking_id for booking_id, _ in rows]
    bookings = booking_service.notice_bookings(session, booking_ids)
    cards = listing_service.listing_cards(session, {b.listing_id for b in bookings.values()})
    balances = payment_service.balances_by_booking(session, host_id, booking_ids)
    disputed = dispute_service.disputed_booking_ids(session, booking_ids)
    items = []
    for booking_id, figures in rows:
        booking = bookings[booking_id]
        card = cards.get(booking.listing_id)
        items.append(
            BookingEarning(
                **_figures(figures).model_dump(),
                booking_id=booking_id,
                listing_id=booking.listing_id,
                listing_title=card.title if card is not None else None,
                start_time=booking.start_time,
                end_time=booking.end_time,
                booking_status=booking.status,
                state=_state(balances.get(booking_id), booking_id in disputed),
            )
        )
    return EarningsReport(
        period_from=start,
        period_to=end,
        totals=_figures(payment_service.host_figures(session, host_id, start, end)),
        balances=_balances(session, host_id),
        bookings=items,
        limit=limit,
        offset=offset,
        total=total,
    )


def _payout_responses(session: Session, payouts: list[Payout]) -> list[PayoutResponse]:
    items: dict[uuid.UUID, list[PayoutItemResponse]] = {payout.id: [] for payout in payouts}
    if payouts:
        rows = session.execute(
            select(PayoutItem)
            .where(PayoutItem.payout_id.in_(list(items)))
            .order_by(PayoutItem.payout_id, PayoutItem.booking_id)
        ).scalars()
        for item in rows:
            items[item.payout_id].append(
                PayoutItemResponse(booking_id=item.booking_id, amount_paise=item.amount_paise)
            )
    return [
        PayoutResponse(
            id=payout.id,
            status=payout.status,
            period_start=payout.period_start,
            period_end=payout.period_end,
            gross_paise=payout.gross_paise,
            commission_paise=payout.commission_paise,
            refunds_paise=payout.refunds_paise,
            penalty_share_paise=payout.penalty_share_paise,
            net_paise=payout.net_paise,
            provider_reference=payout.provider_reference,
            failure_reason=payout.failure_reason,
            created_at=payout.created_at,
            completed_at=payout.completed_at,
            items=items[payout.id],
        )
        for payout in payouts
    ]


def _page(
    session: Session, conditions: list[ColumnElement[bool]], limit: int, offset: int
) -> tuple[list[Payout], int]:
    total = session.scalar(select(func.count()).select_from(Payout).where(*conditions)) or 0
    payouts = list(
        session.execute(
            select(Payout)
            .where(*conditions)
            .order_by(Payout.created_at.desc(), Payout.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return payouts, total


def my_payouts(session: Session, principal: Principal, limit: int, offset: int) -> PayoutPage:
    """EARN-F6..F8: the host's payouts, newest first."""
    host_id = _own_host(session, principal)
    payouts, total = _page(session, [Payout.host_id == host_id], limit, offset)
    return PayoutPage(
        items=_payout_responses(session, payouts), limit=limit, offset=offset, total=total
    )


def list_payouts(
    session: Session,
    status: PayoutStatus | None,
    host_id: uuid.UUID | None,
    limit: int,
    offset: int,
) -> AdminPayoutPage:
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(Payout.status == status)
    if host_id is not None:
        conditions.append(Payout.host_id == host_id)
    payouts, total = _page(session, conditions, limit, offset)
    responses = _payout_responses(session, payouts)
    return AdminPayoutPage(
        items=[
            AdminPayout(
                **response.model_dump(),
                host_id=payout.host_id,
                attempts=payout.attempts,
                updated_at=payout.updated_at,
            )
            for payout, response in zip(payouts, responses, strict=True)
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


# ---------- making payouts ----------


def _paid_before(session: Session, booking_ids: list[uuid.UUID]) -> dict[uuid.UUID, LedgerFigures]:
    """What earlier completed payouts already covered of each booking."""
    rows = session.execute(
        select(
            PayoutItem.booking_id,
            func.sum(PayoutItem.gross_paise),
            func.sum(PayoutItem.commission_paise),
            func.sum(PayoutItem.refunds_paise),
            func.sum(PayoutItem.penalty_share_paise),
        )
        .join(Payout, Payout.id == PayoutItem.payout_id)
        .where(PayoutItem.booking_id.in_(booking_ids), Payout.status == "COMPLETED")
        .group_by(PayoutItem.booking_id)
    ).all()
    return {
        row[0]: LedgerFigures(int(row[1]), int(row[2]), int(row[3]), int(row[4])) for row in rows
    }


def _last_period_end(session: Session, host_id: uuid.UUID) -> datetime | None:
    return session.scalar(
        select(func.max(Payout.period_end)).where(
            Payout.host_id == host_id, Payout.status == "COMPLETED"
        )
    )


def _lock_host(session: Session, host_id: uuid.UUID) -> None:
    """Payouts of one host one at a time: making one (which reads the balances) and finishing
    one (which moves them) never overlap, so the same money is never claimed twice."""
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"payout:{host_id}", 0)))
    )


def claim_payout(session: Session, host_id: uuid.UUID, minimum_paise: int) -> uuid.UUID | None:
    """Step 1 for one host: a PENDING payout of their eligible available money, if it reaches
    `minimum_paise` and nothing else is in flight for them. Commits when it makes one."""
    _lock_host(session, host_id)
    standing = host_service.get_standing(session, host_id)
    if standing is None or standing.verification_status == "SUSPENDED":
        session.rollback()  # a suspended host's money waits (DECISIONS D68)
        return None
    available = {
        booking_id: balance.available_paise
        for booking_id, balance in payment_service.balances_by_booking(session, host_id).items()
        if balance.available_paise
    }
    held = dispute_service.disputed_booking_ids(session, available)
    amounts = {booking: amount for booking, amount in available.items() if booking not in held}
    net = sum(amounts.values())
    if net < max(minimum_paise, 1):
        session.rollback()
        return None
    bookings = sorted(amounts)
    lifetime = payment_service.booking_figures(session, bookings)
    before = _paid_before(session, bookings)
    shares = {
        booking: lifetime.get(booking, LedgerFigures()) - before.get(booking, LedgerFigures())
        for booking in bookings
    }
    totals = sum(shares.values(), LedgerFigures())
    if totals.net_paise != net:  # pending money on a released booking would cause this
        log.warning("earnings.breakdown_mismatch", host_id=str(host_id))
    now = clock.now()
    payout_id: uuid.UUID | None = session.scalar(
        pg_insert(Payout)
        .values(
            id=uuid.uuid4(),
            host_id=host_id,
            period_start=_last_period_end(session, host_id),
            period_end=now,
            gross_paise=totals.gross_paise,
            commission_paise=totals.commission_paise,
            refunds_paise=totals.refunds_paise,
            penalty_share_paise=totals.penalty_share_paise,
            net_paise=net,
            status="PENDING",
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=[Payout.host_id],
            index_where=text(IN_FLIGHT_CONDITION),  # literal: see the model
        )
        .returning(Payout.id)
    )
    if payout_id is None:  # one is already in flight; it is sent (again) by `send_due`
        session.rollback()
        return None
    session.add_all(
        PayoutItem(
            payout_id=payout_id,
            booking_id=booking,
            amount_paise=amounts[booking],
            gross_paise=shares[booking].gross_paise,
            commission_paise=shares[booking].commission_paise,
            refunds_paise=shares[booking].refunds_paise,
            penalty_share_paise=shares[booking].penalty_share_paise,
        )
        for booking in bookings
    )
    session.commit()
    log.info("earnings.payout_created", payout_id=str(payout_id), bookings=len(bookings))
    return payout_id


@dataclass(frozen=True)
class _Send:
    payout_id: uuid.UUID
    host_id: uuid.UUID
    amount_paise: int


def _claim_sends(session: Session, *, batch: int) -> list[_Send]:
    """Step 2: take PENDING payouts, and PROCESSING ones whose lease ended, and commit."""
    now = clock.now()
    payouts = session.execute(
        select(Payout)
        .where(
            (Payout.status == "PENDING")
            | ((Payout.status == "PROCESSING") & (Payout.lease_until <= now))
        )
        .order_by(Payout.created_at, Payout.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).scalars()
    sends = []
    for payout in list(payouts):
        payout.status = "PROCESSING"
        payout.attempts += 1
        payout.lease_until = now + PAYOUT_LEASE
        payout.updated_at = now
        sends.append(_Send(payout.id, payout.host_id, payout.net_paise))
    session.commit()
    return sends


def _send(session: Session, provider: PayoutProvider, send: _Send) -> bool:
    """Steps 2 and 3 for one payout: call the provider, then apply its answer."""
    reason = None
    try:
        transfer = provider.transfer(
            host_id=send.host_id,
            amount_paise=send.amount_paise,
            idempotency_key=f"payout:{send.payout_id}",
        )
    except PayoutError as error:
        transfer, reason = None, error.reason
    _lock_host(session, send.host_id)
    payout = session.get(Payout, send.payout_id, with_for_update=True, populate_existing=True)
    if payout is None or payout.status != "PROCESSING":  # finished elsewhere meanwhile
        session.rollback()
        return False
    now = clock.now()
    payout.lease_until = None
    payout.updated_at = now
    payload = {
        "payout_id": str(payout.id),
        "host_id": str(payout.host_id),
        "net_paise": payout.net_paise,
    }
    if transfer is None:
        payout.status = "FAILED"
        payout.failure_reason = reason
        outbox.publish(session, PAYOUT_FAILED, payload)
        session.commit()
        PAYOUTS.labels("FAILED").inc()
        log.error("earnings.payout_failed", payout_id=str(send.payout_id), reason=reason)
        return False
    items = session.execute(
        select(PayoutItem.booking_id, PayoutItem.amount_paise).where(
            PayoutItem.payout_id == payout.id
        )
    ).all()
    payment_service.record_payout(
        session, payout.host_id, payout.id, {booking: amount for booking, amount in items}
    )
    payout.status = "COMPLETED"
    payout.provider_reference = transfer.reference
    payout.completed_at = now
    outbox.publish(session, PAYOUT_COMPLETED, {**payload, "bookings": len(items)})
    session.commit()
    PAYOUTS.labels("COMPLETED").inc()
    log.info("earnings.payout_completed", payout_id=str(send.payout_id))
    return True


def send_due(session: Session, provider: PayoutProvider, *, batch: int = 50) -> PayoutRun:
    """Send claimed payouts (the worker runs this every minute)."""
    results = [_send(session, provider, send) for send in _claim_sends(session, batch=batch)]
    completed = sum(results)
    return PayoutRun(created=0, completed=completed, failed=len(results) - completed)


def process_payouts(session: Session, provider: PayoutProvider) -> PayoutRun:
    """The weekly payout run: claim a payout for every host with money available, then send
    them. Commits as it goes."""
    minimum = load_policies(session).min_payout_paise
    session.rollback()  # end the read; each host gets its own transaction
    created = 0
    for host_id in payment_service.hosts_with_available_money(session):
        created += claim_payout(session, host_id, minimum) is not None
    sent = PayoutRun(created=0, completed=0, failed=0)
    while True:
        batch = send_due(session, provider)
        if not batch.completed and not batch.failed:
            break
        sent = PayoutRun(
            created=0, completed=sent.completed + batch.completed, failed=sent.failed + batch.failed
        )
    log.info("earnings.payouts_processed", created=created, completed=sent.completed)
    return PayoutRun(created=created, completed=sent.completed, failed=sent.failed)


def admin_process(
    session: Session,
    principal: Principal,
    provider: PayoutProvider,
    idempotency_key: str | None,
    meta: RequestMeta,
    idempotency_cache: IdempotencyCache | None = None,
) -> PayoutRun:
    """`POST /admin/payouts/process` (spec 8.12, 14.1: `Idempotency-Key` required): run the
    payouts now, audited. A retry with the key gets the first run's answer (from Redis when
    `idempotency_cache` has it, spec 13)."""
    key = idempotency.check_key(idempotency_key)
    scope = f"{PROCESS_SCOPE}:{principal.user_id}"
    stored = idempotency.begin(
        session, scope, key, idempotency.fingerprint({}), cache=idempotency_cache
    )
    if stored is not None:
        session.rollback()
        return PayoutRun.model_validate(stored.body)
    audit.record(
        session,
        action="payout.process",
        entity_type="payout_run",
        entity_id=None,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
    )
    # Store a first answer with the key, so a retry during the run does not start another.
    idempotency.finish(
        session, scope, key, 200, PayoutRun(created=0, completed=0, failed=0).model_dump()
    )
    session.commit()
    result = process_payouts(session, provider)
    idempotency.finish(session, scope, key, 200, result.model_dump(), cache=idempotency_cache)
    session.commit()
    return result
