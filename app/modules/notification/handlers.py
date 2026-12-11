"""Outbox handlers of the Notification module (registered by the worker): events become
notifications (NOTIF-R1). They run inside the dispatcher's transaction and are idempotent
(every row has a dedupe key)."""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, Handler, HandlerRegistry
from app.modules.booking import service as booking_service
from app.modules.dispute import service as dispute_service
from app.modules.earnings import service as earnings_service
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service
from app.modules.notification import service
from app.modules.payment import service as payment_service


def _booking_id(event: Event) -> uuid.UUID:
    return uuid.UUID(event.payload["booking_id"])


def _payment_id(event: Event) -> uuid.UUID:
    return uuid.UUID(event.payload["payment_id"])


def _confirmed(session: Session, event: Event) -> None:
    service.booking_confirmed(session, _booking_id(event))


def _cancelled(session: Session, event: Event) -> None:
    service.booking_cancelled(
        session,
        _booking_id(event),
        was=str(event.payload.get("from")),
        refund_paise=int(event.payload.get("refund_paise", 0)),
        by=str(event.payload.get("by", "driver")),
    )


def _checked_in(session: Session, event: Event) -> None:
    service.about_booking(session, _booking_id(event), "entry_recorded")


def _completed(session: Session, event: Event) -> None:
    service.about_booking(
        session,
        _booking_id(event),
        "booking_completed",
        late_fee_paise=int(event.payload.get("late_fee_paise", 0)),
    )


def _payment_failed(session: Session, event: Event) -> None:
    service.about_booking(
        session, _booking_id(event), "payment_failed", subject_id=_payment_id(event)
    )


def _refunded(session: Session, event: Event) -> None:
    service.about_booking(
        session,
        _booking_id(event),
        "refund_paid",
        subject_id=_payment_id(event),
        amount_paise=int(event.payload["amount_paise"]),
    )


def _penalty(notification_type: str) -> Handler:
    def handle(session: Session, event: Event) -> None:
        # One "could not charge" message per fee, however many attempts fail.
        service.about_booking(
            session,
            _booking_id(event),
            notification_type,
            subject_id=_payment_id(event),
            amount_paise=int(event.payload["amount_paise"]),
        )

    return handle


def _host_reviewed(result: str) -> Handler:
    def handle(session: Session, event: Event) -> None:
        service.host_verification(
            session,
            uuid.UUID(event.payload["user_id"]),
            uuid.UUID(event.payload["host_id"]),
            result,
            event.id,
        )

    return handle


def _listing_moderated(session: Session, event: Event) -> None:
    service.listing_moderated(
        session, uuid.UUID(event.payload["listing_id"]), str(event.payload["action"]), event.id
    )


def _dispute(session: Session, event: Event) -> None:
    payload = event.payload
    ids = {
        "booking_id": uuid.UUID(payload["booking_id"]),
        "dispute_id": uuid.UUID(payload["dispute_id"]),
        "driver_id": uuid.UUID(payload["driver_id"]),
        "host_user_id": uuid.UUID(payload["host_user_id"]),
    }
    if event.topic == dispute_service.DISPUTE_OPENED:
        service.dispute_opened(session, opened_as=str(payload["opened_as"]), **ids)
    else:
        service.dispute_resolved(
            session,
            outcome=payload.get("outcome"),
            refund_paise=int(payload.get("refund_paise") or 0),
            resolution=payload.get("resolution"),
            **ids,
        )


def _payout(session: Session, event: Event) -> None:
    service.payout_processed(
        session,
        uuid.UUID(event.payload["host_id"]),
        uuid.UUID(event.payload["payout_id"]),
        int(event.payload["net_paise"]),
        int(event.payload.get("bookings") or 0),
    )


def register(registry: HandlerRegistry) -> None:
    registry.register(booking_service.BOOKING_CONFIRMED, _confirmed)
    registry.register(booking_service.BOOKING_CANCELLED, _cancelled)
    registry.register(booking_service.BOOKING_CHECKED_IN, _checked_in)
    registry.register(booking_service.BOOKING_COMPLETED, _completed)
    registry.register(payment_service.PAYMENT_FAILED, _payment_failed)
    registry.register(payment_service.PAYMENT_REFUNDED, _refunded)
    registry.register(payment_service.PENALTY_CHARGED, _penalty("penalty_charged"))
    registry.register(payment_service.PENALTY_FAILED, _penalty("penalty_failed"))
    registry.register(payment_service.PENALTY_WAIVED, _penalty("penalty_waived"))
    registry.register(host_service.HOST_VERIFIED, _host_reviewed("VERIFIED"))
    registry.register(host_service.HOST_REJECTED, _host_reviewed("REJECTED"))
    registry.register(listing_service.LISTING_MODERATED, _listing_moderated)
    registry.register(dispute_service.DISPUTE_OPENED, _dispute)
    registry.register(dispute_service.DISPUTE_RESOLVED, _dispute)
    registry.register(earnings_service.PAYOUT_COMPLETED, _payout)
