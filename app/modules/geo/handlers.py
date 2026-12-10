"""Outbox handlers of the Geo module (registered by the worker): a listing change makes the
cached nearby-search candidate lists around it stale (GEO-R1). Bumping a version counter
twice is harmless, so the handlers are idempotent; if Redis is down they do nothing (cached
lists expire within the cache TTL anyway)."""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, HandlerRegistry
from app.modules.availability import service as availability_service
from app.modules.geo import service
from app.modules.geo.cache import GeoCache
from app.modules.listing import service as listing_service

LISTING_TOPICS = (
    listing_service.LISTING_CREATED,
    listing_service.LISTING_UPDATED,
    listing_service.LISTING_ACTIVATED,
    listing_service.LISTING_DEACTIVATED,
    listing_service.LISTING_MODERATED,
    availability_service.AVAILABILITY_CHANGED,  # spec 13: availability changes bump too
)


def register(registry: HandlerRegistry, cache: GeoCache) -> None:
    def listing_changed(session: Session, event: Event) -> None:
        service.invalidate_listing(session, cache, uuid.UUID(event.payload["listing_id"]))

    for topic in LISTING_TOPICS:
        registry.register(topic, listing_changed)
