"""Outbox handlers of the Payment module (registered by the worker). They run inside the
dispatcher's transaction and are idempotent."""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, HandlerRegistry
from app.modules.booking import service as booking_service
from app.modules.dispute import service as dispute_service
from app.modules.payment import service


def _settle(session: Session, event: Event) -> None:
    """PAY-R4: confirm the booking if the webhook request could not (spec 11.3 step 6)."""
    service.settle_from_event(session, uuid.UUID(event.payload["payment_id"]))


def _booking_cancelled(session: Session, event: Event) -> None:
    """Refund what the cancelled booking's policy allows (BOOK-R7, LIST-R4); with no refund
    on its way, the share the host keeps is released at once (DECISIONS D75)."""
    booking_id = uuid.UUID(event.payload["booking_id"])
    service.refund_cancelled_booking(session, booking_id, int(event.payload.get("refund_paise", 0)))
    service.release_due_booking(session, booking_id)


def _booking_no_show(session: Session, event: Event) -> None:
    """A confirmed booking's pass expired unused: the host's earnings are released (D75)."""
    service.release_due_booking(session, uuid.UUID(event.payload["booking_id"]))


def _booking_completed(session: Session, event: Event) -> None:
    """The host's earnings for a completed booking become available (spec 8.12), and a driver
    who left late owes the late fee, collected by the worker afterwards (spec 11.5)."""
    booking_id = uuid.UUID(event.payload["booking_id"])
    service.release_completed_booking(session, booking_id)
    service.open_penalty(session, booking_id, int(event.payload.get("late_fee_paise", 0)))


def _dispute_resolved(session: Session, event: Event) -> None:
    """A settled dispute: pay the refund the admin granted, release what was held (8.15)."""
    service.dispute_resolved(
        session,
        uuid.UUID(event.payload["booking_id"]),
        uuid.UUID(event.payload["dispute_id"]),
        int(event.payload.get("refund_paise", 0)),
    )


def register(registry: HandlerRegistry) -> None:
    registry.register(service.PAYMENT_CAPTURED, _settle)
    registry.register(service.PAYMENT_AUTHORIZED, _settle)
    registry.register(booking_service.BOOKING_CANCELLED, _booking_cancelled)
    registry.register(booking_service.BOOKING_COMPLETED, _booking_completed)
    registry.register(booking_service.BOOKING_NO_SHOW, _booking_no_show)
    registry.register(dispute_service.DISPUTE_RESOLVED, _dispute_resolved)
