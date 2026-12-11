"""Outbox handlers of the Risk module (registered by the worker; RISK-F1). They run inside the
dispatcher's transaction and are idempotent: the first thing each records is the event."""

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.outbox import Event, Handler, HandlerRegistry
from app.modules.access import service as access_service
from app.modules.booking import service as booking_service
from app.modules.identity import service as identity_service
from app.modules.listing import service as listing_service
from app.modules.payment import service as payment_service
from app.modules.risk import service
from app.modules.risk.rules import Window

WHERE_AND_WHAT = frozenset({"title", "latitude", "longitude"})


def _uuid(value: object) -> uuid.UUID | None:
    return uuid.UUID(str(value)) if value else None


def _booking_created(session: Session, event: Event) -> None:
    payload = event.payload
    if "start" not in payload:  # published before Gate 8 carried the window
        return
    service.observe_booking_created(
        session,
        event.id,
        uuid.UUID(payload["user_id"]),
        uuid.UUID(payload["listing_id"]),
        Window(datetime.fromisoformat(payload["start"]), datetime.fromisoformat(payload["end"])),
    )


def _booking_cancelled(session: Session, event: Event) -> None:
    service.observe_booking_cancelled(
        session,
        event.id,
        uuid.UUID(event.payload["booking_id"]),
        uuid.UUID(event.payload["user_id"]),
        event.payload.get("by"),
    )


def _payment_failed(session: Session, event: Event) -> None:
    service.observe_payment_failed(
        session,
        event.id,
        uuid.UUID(event.payload["user_id"]),
        uuid.UUID(event.payload["payment_id"]),
    )


def _scan_denied(session: Session, event: Event) -> None:
    payload = event.payload
    service.observe_scan_denied(
        session,
        event.id,
        str(payload.get("reason")),
        _uuid(payload.get("booking_id")),
        _uuid(payload.get("scanner_id")),
        _uuid(payload.get("listing_id")),
    )


def _listing(*, created: bool = False) -> Handler:
    def handle(session: Session, event: Event) -> None:
        rejected = event.payload.get("action") == "reject"
        if event.topic == listing_service.LISTING_MODERATED and not rejected:
            return
        if event.topic == listing_service.LISTING_UPDATED and not (
            WHERE_AND_WHAT & set(event.payload.get("fields") or [])
        ):
            return  # photos, prices and the like cannot make it a duplicate
        service.observe_listing(
            session,
            event.id,
            uuid.UUID(event.payload["host_id"]),
            uuid.UUID(event.payload["listing_id"]),
            created=created,
            rejected=rejected,
        )

    return handle


def _token_reused(session: Session, event: Event) -> None:
    service.observe_refresh_token_reuse(session, event.id, uuid.UUID(event.payload["user_id"]))


def register(registry: HandlerRegistry) -> None:
    registry.register(booking_service.BOOKING_CREATED, _booking_created)
    registry.register(booking_service.BOOKING_CANCELLED, _booking_cancelled)
    registry.register(payment_service.PAYMENT_FAILED, _payment_failed)
    registry.register(access_service.ACCESS_DENIED, _scan_denied)
    registry.register(listing_service.LISTING_CREATED, _listing(created=True))
    registry.register(listing_service.LISTING_UPDATED, _listing())
    registry.register(listing_service.LISTING_MODERATED, _listing())
    registry.register(identity_service.REFRESH_TOKEN_REUSED, _token_reused)
