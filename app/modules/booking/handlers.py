"""Outbox handlers of the Booking module (registered by the worker). They run inside the
dispatcher's transaction and are idempotent."""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, HandlerRegistry
from app.modules.booking import service
from app.modules.listing import service as listing_service


def _listing_deactivated(session: Session, event: Event) -> None:
    """LIST-R4: the host chose to cancel the listing's bookings when switching it off."""
    if event.payload.get("cancel_existing"):
        service.cancel_for_listing(session, uuid.UUID(event.payload["listing_id"]))


def register(registry: HandlerRegistry) -> None:
    registry.register(listing_service.LISTING_DEACTIVATED, _listing_deactivated)
