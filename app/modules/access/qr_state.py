"""`qr:{credentialId}` (spec 13): the final state of a pass, for a fast refusal.

Only states that can never change are kept: a revoked pass, or a pass whose booking is
COMPLETED or CANCELLED. With one of these in Redis, a scan answers from it without reading the
pass or the booking row (and without the booking row lock), and gives exactly the answer the
database path gives: the same steps decide it, from the same booking data. The refusal is still
logged in `entry_logs`, in PostgreSQL, like every attempt.

Kept until the pass's validity window ends (after which the token itself says "expired").
Written only after the transaction that read the final state has committed. With Redis off,
failing or wiped, scans read PostgreSQL as before.
"""

import uuid

from pydantic import BaseModel, ValidationError
from redis import RedisError

from app.core import clock
from app.core.metrics import CACHE_LOOKUPS
from app.core.redis import RedisGuard
from app.modules.booking.service import AccessBooking

FINAL_BOOKING_STATUSES = frozenset({"COMPLETED", "CANCELLED"})


class FinalPass(BaseModel):
    booking: AccessBooking
    revoked: bool


class QrStateCache:
    def __init__(self, guard: RedisGuard) -> None:
        self._guard = guard

    @staticmethod
    def key(token_id: uuid.UUID) -> str:
        return f"qr:{token_id}"

    def get(self, token_id: uuid.UUID) -> FinalPass | None:
        client = self._guard.client()
        if client is None:
            CACHE_LOOKUPS.labels("qr", "bypass").inc()
            return None
        try:
            raw = client.get(self.key(token_id))
        except (RedisError, OSError) as exc:
            self._guard.failed("qr_get", exc)
            CACHE_LOOKUPS.labels("qr", "bypass").inc()
            return None
        if raw is None:
            CACHE_LOOKUPS.labels("qr", "miss").inc()
            return None
        try:
            found = FinalPass.model_validate_json(raw)
        except ValidationError:  # written by another version: ignore it
            CACHE_LOOKUPS.labels("qr", "miss").inc()
            return None
        CACHE_LOOKUPS.labels("qr", "hit").inc()
        return found

    def remember(self, token_id: uuid.UUID, final: FinalPass, valid_until: int) -> None:
        """Call once the state is committed. `valid_until`: the pass's end, epoch seconds."""
        client = self._guard.client()
        seconds = valid_until - int(clock.now().timestamp())
        if client is None or seconds <= 0:
            return
        try:
            client.set(self.key(token_id), final.model_dump_json(), ex=seconds)
        except (RedisError, OSError) as exc:
            self._guard.failed("qr_set", exc)
