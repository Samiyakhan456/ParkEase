"""Dispute service (spec 8.15, ADMIN-F7): the only code that writes `disputes`.

The driver of a booking, or the host of its listing, opens a dispute about it while it is paid
for (confirmed, checked in, completed or cancelled) and up to `DISPUTE_WINDOW` after its end.
A booking has one active dispute at a time (the partial unique index; a second request gets
`DISPUTE_ALREADY_OPEN`). While one is `OPEN` or `UNDER_REVIEW`, the Payment module does not
release the booking's earnings to the host and the Earnings module leaves the booking out of
payouts (`has_open_dispute`, `disputed_booking_ids`). An admin moves it to `UNDER_REVIEW`, then
settles it: `RESOLVED`, optionally with a refund, or `REJECTED` (audited). Settling publishes
`dispute.resolved`, on which the Payment module requests the refund and releases what is
held, and both sides are notified.
"""

import uuid
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import audit, clock, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.modules.booking import service as booking_service
from app.modules.booking.service import NoticeBooking
from app.modules.dispute.models import ACTIVE, ACTIVE_CONDITION, Dispute
from app.modules.dispute.schemas import (
    AdminDispute,
    AdminDisputePage,
    DisputeList,
    DisputeResponse,
    DisputeStatus,
    OpenDisputeRequest,
    UpdateDisputeRequest,
)
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service

log = get_logger(__name__)

DISPUTE_OPENED = "dispute.opened"
DISPUTE_RESOLVED = "dispute.resolved"  # RESOLVED or REJECTED: settled either way

DISPUTE_WINDOW = timedelta(days=7)  # after the booking's end (DECISIONS D67)
DISPUTABLE = frozenset({"CONFIRMED", "CHECKED_IN", "COMPLETED", "CANCELLED"})
NEXT: dict[str, frozenset[str]] = {
    "OPEN": frozenset({"UNDER_REVIEW", "RESOLVED", "REJECTED"}),
    "UNDER_REVIEW": frozenset({"RESOLVED", "REJECTED"}),
    "RESOLVED": frozenset(),
    "REJECTED": frozenset(),
}


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "No such dispute.", 404)


def _response(dispute: Dispute) -> DisputeResponse:
    return DisputeResponse(
        id=dispute.id,
        booking_id=dispute.booking_id,
        opened_as=dispute.opened_as,
        reason=dispute.reason,
        status=dispute.status,
        resolution=dispute.resolution,
        refund_paise=dispute.refund_paise,
        created_at=dispute.created_at,
        resolved_at=dispute.resolved_at,
    )


def _host_user(session: Session, listing_id: uuid.UUID) -> uuid.UUID | None:
    host_id = listing_service.host_id_of(session, listing_id)
    standing = None if host_id is None else host_service.get_standing(session, host_id)
    return None if standing is None else standing.user_id


def _payload(dispute: Dispute, **extra: Any) -> dict[str, Any]:
    return {
        "dispute_id": str(dispute.id),
        "booking_id": str(dispute.booking_id),
        "opened_as": dispute.opened_as,
        "driver_id": str(dispute.driver_id),
        "host_user_id": str(dispute.host_user_id),
        **extra,
    }


# ---------- opening (drivers and hosts) ----------


def open_dispute(
    session: Session, principal: Principal, booking_id: uuid.UUID, data: OpenDisputeRequest
) -> DisputeResponse:
    """The booking's driver or its listing's host disputes it (spec 8.15)."""
    booking = booking_service.notice_bookings(session, [booking_id]).get(booking_id)
    host_user_id = None if booking is None else _host_user(session, booking.listing_id)
    if booking is None or host_user_id is None:
        raise AppError("NOT_FOUND", "No such booking.", 404)
    if principal.user_id == booking.user_id:
        side = "DRIVER"
    elif principal.user_id == host_user_id:
        side = "HOST"
    else:
        raise AppError("NOT_FOUND", "No such booking.", 404)
    _check_disputable(booking, clock.now())
    now = clock.now()
    dispute_id = session.scalar(
        pg_insert(Dispute)
        .values(
            id=uuid.uuid4(),
            booking_id=booking.id,
            opened_by=principal.user_id,
            opened_as=side,
            driver_id=booking.user_id,
            host_user_id=host_user_id,
            reason=data.reason,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=[Dispute.booking_id],
            index_where=text(ACTIVE_CONDITION),  # literal: see the model
        )
        .returning(Dispute.id)
    )
    if dispute_id is None:
        session.rollback()
        raise AppError(
            "DISPUTE_ALREADY_OPEN",
            "This booking already has a dispute being looked at.",
            409,
        )
    dispute = session.get(Dispute, dispute_id)
    if dispute is None:  # pragma: no cover - inserted just above, in this transaction
        raise _not_found()
    outbox.publish(session, DISPUTE_OPENED, _payload(dispute))
    response = _response(dispute)
    session.commit()
    log.info("dispute.opened", dispute_id=str(dispute_id), booking_id=str(booking_id), side=side)
    return response


def _check_disputable(booking: NoticeBooking, now: datetime) -> None:
    if booking.status not in DISPUTABLE:
        raise AppError(
            "INVALID_TRANSITION",
            "Only a booking that was paid for can be disputed.",
            409,
            {"status": booking.status},
        )
    if now > booking.end_time + DISPUTE_WINDOW:
        raise AppError(
            "INVALID_TRANSITION",
            "Disputes can be opened up to 7 days after the booking ends.",
            409,
            {"status": booking.status, "reason": "window_closed"},
        )


def _mine(principal: Principal) -> ColumnElement[bool]:
    return or_(
        Dispute.driver_id == principal.user_id,
        Dispute.host_user_id == principal.user_id,
        Dispute.opened_by == principal.user_id,
    )


def list_mine(session: Session, principal: Principal, limit: int) -> DisputeList:
    """Disputes about your bookings or your listings, newest first."""
    disputes = session.execute(
        select(Dispute)
        .where(_mine(principal))
        .order_by(Dispute.created_at.desc(), Dispute.id)
        .limit(limit)
    ).scalars()
    return DisputeList(items=[_response(dispute) for dispute in disputes])


def get_dispute(session: Session, principal: Principal, dispute_id: uuid.UUID) -> DisputeResponse:
    dispute = session.get(Dispute, dispute_id)
    if dispute is None:
        raise _not_found()
    involved = principal.user_id in {dispute.driver_id, dispute.host_user_id, dispute.opened_by}
    if not involved and not principal.can(Capability.ADMINISTER):
        raise _not_found()
    return _response(dispute)


# ---------- for the Payment and Earnings modules ----------


def has_open_dispute(session: Session, booking_id: uuid.UUID) -> bool:
    """Whether the booking's earnings must be held (spec 8.15)."""
    found = session.scalar(
        select(Dispute.id)
        .where(Dispute.booking_id == booking_id, Dispute.status.in_(ACTIVE))
        .limit(1)
    )
    return found is not None


def disputed_booking_ids(session: Session, booking_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """Those of `booking_ids` with an active dispute (EARN-R1: left out of payouts)."""
    if not booking_ids:
        return set()
    return set(
        session.execute(
            select(Dispute.booking_id).where(
                Dispute.booking_id.in_(list(booking_ids)), Dispute.status.in_(ACTIVE)
            )
        ).scalars()
    )


def count_between(session: Session, start: datetime, end: datetime) -> int:
    """Disputes opened in [start, end) (spec 20.3 dispute rate)."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(Dispute)
            .where(Dispute.created_at >= start, Dispute.created_at < end)
        )
        or 0
    )


# ---------- admin (ADMIN-F7) ----------


def _admin_disputes(session: Session, disputes: list[Dispute]) -> list[AdminDispute]:
    bookings = booking_service.notice_bookings(session, {d.booking_id for d in disputes})
    items = []
    for dispute in disputes:
        booking = bookings[dispute.booking_id]
        items.append(
            AdminDispute(
                **_response(dispute).model_dump(),
                opened_by=dispute.opened_by,
                driver_id=dispute.driver_id,
                host_user_id=dispute.host_user_id,
                listing_id=booking.listing_id,
                booking_status=booking.status,
                booking_amount_paise=booking.amount_paise,
                resolved_by=dispute.resolved_by,
                updated_at=dispute.updated_at,
            )
        )
    return items


def list_disputes(
    session: Session, status: DisputeStatus | None, limit: int, offset: int
) -> AdminDisputePage:
    """The admin queue: oldest first, so nothing waits forever."""
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(Dispute.status == status)
    total = session.scalar(select(func.count()).select_from(Dispute).where(*conditions))
    disputes = list(
        session.execute(
            select(Dispute)
            .where(*conditions)
            .order_by(Dispute.created_at, Dispute.id)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return AdminDisputePage(
        items=_admin_disputes(session, disputes), limit=limit, offset=offset, total=total or 0
    )


def admin_get(session: Session, dispute_id: uuid.UUID) -> AdminDispute:
    dispute = session.get(Dispute, dispute_id)
    if dispute is None:
        raise _not_found()
    return _admin_disputes(session, [dispute])[0]


def update(
    session: Session,
    principal: Principal,
    dispute_id: uuid.UUID,
    data: UpdateDisputeRequest,
    meta: RequestMeta,
) -> AdminDispute:
    """Review or settle a dispute (audited). A refund cannot exceed what the booking cost; the
    Payment module pays it (capped at what is still refundable)."""
    dispute = session.get(Dispute, dispute_id, with_for_update=True, populate_existing=True)
    if dispute is None:
        raise _not_found()
    if data.status not in NEXT[dispute.status]:
        raise AppError(
            "INVALID_TRANSITION",
            f"A dispute that is {dispute.status} cannot become {data.status}.",
            409,
            {"from": dispute.status, "to": data.status},
        )
    booking = booking_service.notice_bookings(session, [dispute.booking_id])[dispute.booking_id]
    if data.refund_paise > booking.amount_paise:
        raise AppError(
            "VALIDATION_ERROR",
            "The refund cannot be more than the booking cost.",
            422,
            {"booking_amount_paise": booking.amount_paise, "refund_paise": data.refund_paise},
        )
    before = {"status": dispute.status}
    now = clock.now()
    dispute.status = data.status
    dispute.updated_at = now
    settled = data.status in {"RESOLVED", "REJECTED"}
    if settled:
        dispute.resolution = data.resolution
        dispute.refund_paise = data.refund_paise
        dispute.resolved_by = principal.user_id
        dispute.resolved_at = now
    audit.record(
        session,
        action=f"dispute.{data.status.lower()}",
        entity_type="dispute",
        entity_id=dispute.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after={
            "status": data.status,
            "resolution": data.resolution,
            "refund_paise": data.refund_paise,
        },
    )
    if settled:
        outbox.publish(
            session,
            DISPUTE_RESOLVED,
            _payload(
                dispute,
                outcome=data.status,
                refund_paise=data.refund_paise,
                resolution=data.resolution,
            ),
        )
    session.flush()
    response = _admin_disputes(session, [dispute])[0]
    session.commit()
    log.info("dispute.updated", dispute_id=str(dispute_id), status=data.status)
    return response
