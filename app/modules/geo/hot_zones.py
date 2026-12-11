"""Hot zones (spec 13; owner's choice at Gate 8b, DECISIONS D76): how often each area was
searched over the last `window_seconds`, counted in Redis.

An area is a precision-6 geohash cell (about 1.2 km by 0.6 km here). Each first-page search
adds one to its centre's cell in the sorted set of the current time bucket
(`hotzones:{bucket start}`, buckets of a twelfth of the window, at least a minute); reading
adds up the buckets of the window. Counts are approximate (a bucket at the window's edge
counts whole) and are lost with Redis, which is fine for a "where are drivers looking" view:
the authoritative record of searches is `search_events` in PostgreSQL (GEO-R2). With Redis off
or failing, nothing is counted and the list is empty.
"""

import math
from dataclasses import dataclass
from typing import cast

from redis import RedisError

from app.core import clock
from app.core.metrics import CACHE_LOOKUPS
from app.core.redis import RedisGuard
from app.modules.geo import geohash

PRECISION = 6
BUCKETS_PER_WINDOW = 12
MIN_BUCKET_SECONDS = 60


@dataclass(frozen=True)
class ZoneCount:
    cell: str
    searches: int


class HotZones:
    def __init__(self, guard: RedisGuard, *, window_seconds: int) -> None:
        self._guard = guard
        self.window_seconds = window_seconds
        self.bucket_seconds = max(MIN_BUCKET_SECONDS, window_seconds // BUCKETS_PER_WINDOW)

    def _bucket(self, epoch: int) -> int:
        return epoch - epoch % self.bucket_seconds

    @staticmethod
    def _key(bucket: int) -> str:
        return f"hotzones:{bucket}"

    def count(self, latitude: float, longitude: float) -> None:
        """One search centred here (call after the search's commit)."""
        client = self._guard.client()
        if client is None:
            return
        key = self._key(self._bucket(int(clock.now().timestamp())))
        try:
            pipe = client.pipeline(transaction=False)
            pipe.zincrby(key, 1, geohash.encode(latitude, longitude, PRECISION))
            pipe.expire(key, self.window_seconds + self.bucket_seconds)
            pipe.execute()
        except (RedisError, OSError) as exc:
            self._guard.failed("hot_zones_count", exc)

    def busiest(self, limit: int) -> list[ZoneCount] | None:
        """The `limit` most searched cells of the window, busiest first; None when Redis is
        off or failing."""
        client = self._guard.client()
        if client is None:
            CACHE_LOOKUPS.labels("hot_zones", "bypass").inc()
            return None
        newest = self._bucket(int(clock.now().timestamp()))
        count = math.ceil(self.window_seconds / self.bucket_seconds)
        keys = [self._key(newest - i * self.bucket_seconds) for i in range(count)]
        try:
            totals = cast(list[tuple[bytes, float]], client.zunion(keys, withscores=True))
        except (RedisError, OSError) as exc:
            self._guard.failed("hot_zones_read", exc)
            CACHE_LOOKUPS.labels("hot_zones", "bypass").inc()
            return None
        CACHE_LOOKUPS.labels("hot_zones", "hit").inc()
        ranked = sorted(
            ((member.decode(), int(score)) for member, score in totals),
            key=lambda pair: (-pair[1], pair[0]),
        )
        return [ZoneCount(cell, searches) for cell, searches in ranked[:limit]]
