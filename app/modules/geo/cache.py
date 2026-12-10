"""Redis caches of the Geo module (spec 13). Never the source of truth: every failure is a
miss, and search answers from the database alone when Redis is off or down.

Nearby search (GEO-R1): `nearby:{geohash6}:{filters}` holds the ids of candidate listings
around the centre of the searcher's precision-6 cell, with a signature of the version
counters (`nearby:ver:{geohash5}`) of every precision-5 cell the candidate circle touches.
A change to a listing bumps the counter of its cell, which invalidates every cached list that
could contain it. Results are always rebuilt from the database for the candidate ids, so the
cache can only ever miss a listing that changed in the last few seconds, never show a wrong one.

Place lookup: `places:{hash}` holds geocoder answers for 24 hours (Nominatim asks clients to
cache).
"""

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from redis import Redis, RedisError

from app.core.logging import get_logger
from app.core.metrics import CACHE_LOOKUPS

log = get_logger("app.geo.cache")

VERSION_TTL_SECONDS = 24 * 3600  # far longer than any cached list (at most 120 s)
PLACES_TTL_SECONDS = 24 * 3600


@dataclass(frozen=True)
class CandidateLookup:
    ids: list[uuid.UUID] | None  # set on a hit
    signature: str | None  # versions read with the lookup, to store a fresh list under


class GeoCache:
    def __init__(
        self,
        client: Redis | None,
        *,
        nearby_ttl_seconds: int,
        retry_redis_after: float = 30.0,
    ) -> None:
        self._redis = client
        self._nearby_ttl = nearby_ttl_seconds
        self._retry_after = retry_redis_after
        self._down_until = 0.0

    def _client(self) -> Redis | None:
        if self._redis is None or time.monotonic() < self._down_until:
            return None
        return self._redis

    def _failed(self, operation: str, exc: Exception) -> None:
        self._down_until = time.monotonic() + self._retry_after
        log.warning(
            "geo.cache_unavailable",
            operation=operation,
            error=type(exc).__name__,
            retry_in_seconds=self._retry_after,
        )

    # ---------- nearby search ----------

    @staticmethod
    def version_key(cell: str) -> str:
        return f"nearby:ver:{cell}"

    def lookup_candidates(self, key: str, cells: list[str]) -> CandidateLookup | None:
        """None when Redis is off or failing (search goes straight to the database)."""
        client = self._client()
        if client is None:
            CACHE_LOOKUPS.labels("nearby", "bypass").inc()
            return None
        try:
            pipe = client.pipeline(transaction=False)
            pipe.get(key)
            pipe.mget([self.version_key(cell) for cell in cells])
            raw, versions = pipe.execute()
        except RedisError as exc:
            self._failed("lookup_candidates", exc)
            CACHE_LOOKUPS.labels("nearby", "bypass").inc()
            return None
        signature = _signature(cells, versions)
        if raw is not None:
            try:
                entry = json.loads(raw)
                if entry["sig"] == signature:
                    CACHE_LOOKUPS.labels("nearby", "hit").inc()
                    return CandidateLookup([uuid.UUID(hex=i) for i in entry["ids"]], signature)
            except (ValueError, KeyError, TypeError):
                log.warning("geo.cache_entry_unreadable", key=key)
        return CandidateLookup(None, signature)

    def store_candidates(self, key: str, signature: str, ids: list[uuid.UUID]) -> None:
        client = self._client()
        if client is None:
            return
        entry = json.dumps({"sig": signature, "ids": [i.hex for i in ids]})
        try:
            client.set(key, entry, ex=self._nearby_ttl)
        except RedisError as exc:
            self._failed("store_candidates", exc)

    def bump(self, cell: str) -> bool:
        """Invalidate every cached candidate list that may include a listing in `cell`."""
        client = self._client()
        if client is None:
            return False
        try:
            pipe = client.pipeline(transaction=False)
            pipe.incr(self.version_key(cell))
            pipe.expire(self.version_key(cell), VERSION_TTL_SECONDS)
            pipe.execute()
        except RedisError as exc:
            self._failed("bump", exc)
            return False
        return True

    # ---------- place lookup ----------

    def get_places(self, key: str) -> list[dict[str, Any]] | None:
        client = self._client()
        if client is None:
            CACHE_LOOKUPS.labels("places", "bypass").inc()
            return None
        try:
            raw = client.get(f"places:{key}")
        except RedisError as exc:
            self._failed("get_places", exc)
            CACHE_LOOKUPS.labels("places", "bypass").inc()
            return None
        if raw is None:
            CACHE_LOOKUPS.labels("places", "miss").inc()
            return None
        CACHE_LOOKUPS.labels("places", "hit").inc()
        value: list[dict[str, Any]] = json.loads(raw)
        return value

    def put_places(self, key: str, places: list[dict[str, Any]]) -> None:
        client = self._client()
        if client is None:
            return
        try:
            client.set(f"places:{key}", json.dumps(places), ex=PLACES_TTL_SECONDS)
        except RedisError as exc:
            self._failed("put_places", exc)


def _signature(cells: list[str], versions: list[bytes | None]) -> str:
    pairs = zip(cells, versions, strict=True)
    joined = "|".join(f"{cell}:{(version or b'0').decode()}" for cell, version in pairs)
    return hashlib.sha1(joined.encode(), usedforsecurity=False).hexdigest()
