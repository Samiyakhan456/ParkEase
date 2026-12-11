"""Best-effort operation locks in Redis (spec 13: `booking_lock:{spotId}`,
`entry_lock:{bookingId}`). The database stays authoritative (the exclusion constraint for
bookings, the booking row lock for scans): a lock only makes concurrent requests for the same
thing take turns in Redis instead of colliding in PostgreSQL.

A lock is a key set with NX and a lease (PX) holding a random value; it is released with a
Lua compare-and-delete, so a request whose lease ran out never deletes another's lock. If
Redis is off or failing, or the lock stays busy for `wait_seconds`, the caller goes ahead
without it.
"""

import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager

from redis import RedisError

from app.core.metrics import LOCKS
from app.core.redis import RedisGuard

RELEASE = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""
POLL_SECONDS = 0.01


class Locks:
    def __init__(self, guard: RedisGuard) -> None:
        self._guard = guard

    @contextmanager
    def hold(self, key: str, *, lease_seconds: float, wait_seconds: float) -> Iterator[bool]:
        """Yields True with the lock held, False when going ahead without it."""
        name = key.split(":", 1)[0]
        client = self._guard.client()
        if client is None:
            LOCKS.labels(name, "bypass").inc()
            yield False
            return
        token = secrets.token_hex(16)
        deadline = time.monotonic() + wait_seconds
        acquired = False
        try:
            while True:
                if client.set(key, token, nx=True, px=max(1, int(lease_seconds * 1000))):
                    acquired = True
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(POLL_SECONDS)
        except (RedisError, OSError) as exc:
            self._guard.failed("lock", exc)
            LOCKS.labels(name, "bypass").inc()
            yield False
            return
        LOCKS.labels(name, "acquired" if acquired else "busy").inc()
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    client.eval(RELEASE, 1, key, token)
                except (RedisError, OSError) as exc:  # the lease ends it anyway
                    self._guard.failed("unlock", exc)
