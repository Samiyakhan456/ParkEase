"""Delivery channels (spec 8.13): each behind an interface so providers can be swapped and
faked in tests (spec 6.2 rule 4).

  * IN_APP: the `notifications` row itself (the database is the channel);
  * EMAIL and SMS: `app.core.messaging.Messenger` (development: both land in Mailpit);
  * PUSH: `PushSender`. ParkEase has no mobile app and stores no device tokens yet, so the
    only implementation is a stub that logs, and no notification is routed to push
    (DECISIONS D62).

Logs name the channel and the notification type, never the address or the text.
"""

import uuid
from dataclasses import dataclass
from typing import Protocol

from app.core.logging import get_logger
from app.core.messaging import Messenger

log = get_logger("app.notification")


class PushSender(Protocol):
    def push(self, *, user_id: uuid.UUID, title: str, body: str, purpose: str) -> None:
        """Deliver or raise."""
        ...


class LogPushSender:
    """Development stub: records that a push would have been sent."""

    def push(self, *, user_id: uuid.UUID, title: str, body: str, purpose: str) -> None:
        log.info("push.stub_sent", user_id=str(user_id), purpose=purpose)


@dataclass(frozen=True)
class Channels:
    """What the worker's sender needs: the outgoing senders and the site's base URL for
    links."""

    messenger: Messenger
    push: PushSender
    public_base_url: str
