"""Outbox handlers of the Access module (registered by the worker). They run inside the
dispatcher's transaction and are idempotent."""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, HandlerRegistry
from app.modules.access import service
from app.modules.booking import service as booking_service


def register(registry: HandlerRegistry, active_kid: str) -> None:
    def confirmed(session: Session, event: Event) -> None:
        """QR-F1: every confirmed booking gets its pass."""
        service.issue_for_booking(session, uuid.UUID(event.payload["booking_id"]), active_kid)

    def cancelled(session: Session, event: Event) -> None:
        """Spec 12.3: cancelling a booking revokes its pass."""
        service.revoke_for_cancelled_booking(session, uuid.UUID(event.payload["booking_id"]))

    registry.register(booking_service.BOOKING_CONFIRMED, confirmed)
    registry.register(booking_service.BOOKING_CANCELLED, cancelled)
