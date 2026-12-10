"""Outbox handlers of the Listing module (registered by the worker).

When a host loses their standing (suspended or rejected, HOST-R4) or their account is
suspended or deactivated, their listings go offline. Handlers run inside the dispatcher's
transaction and are idempotent.
"""

import uuid

from sqlalchemy.orm import Session

from app.core.outbox import Event, HandlerRegistry
from app.modules.host import service as host_service
from app.modules.identity import service as identity_service
from app.modules.listing import service


def _host_lost_standing(session: Session, event: Event) -> None:
    service.deactivate_all_for_host(session, uuid.UUID(event.payload["host_id"]), event.topic)


def _account_closed(session: Session, event: Event) -> None:
    standing = host_service.get_standing_for_user(session, uuid.UUID(event.payload["user_id"]))
    if standing is not None:
        service.deactivate_all_for_host(session, standing.host_id, event.topic)


def register(registry: HandlerRegistry) -> None:
    registry.register(host_service.HOST_SUSPENDED, _host_lost_standing)
    registry.register(host_service.HOST_REJECTED, _host_lost_standing)
    registry.register(identity_service.USER_SUSPENDED, _account_closed)
    registry.register(identity_service.USER_DEACTIVATED, _account_closed)
