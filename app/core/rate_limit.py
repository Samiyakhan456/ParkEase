"""Rate limiting: token buckets in Redis, with an in-process fallback (spec 4, 13, 16.3).

A rule allows `capacity` requests at once and refills `capacity` tokens every `period_seconds`.
Buckets live in Redis so every API process shares them; the update is one Lua script, so it is
atomic. If Redis is not configured or fails, the limiter keeps working with per-process buckets
and logs a warning (spec 13: "rate limiting degrades to the in-process limiter"). After a Redis
failure it stays on the fallback for `retry_redis_after` seconds instead of waiting on a dead
connection for every request.

Bucket keys never contain the raw identifier (email, phone, IP): they hold a keyed hash.
"""

import hashlib
import hmac
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from app.core import clock
from app.core.errors import AppError
from app.core.logging import get_logger

log = get_logger("app.rate_limit")

_BUCKET_SCRIPT = """
local capacity = tonumber(ARGV[1])
local refill_per_second = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil or ts == nil then
  tokens = capacity
  ts = now
end
tokens = math.min(capacity, tokens + math.max(0, now - ts) * refill_per_second)
local allowed = 0
local retry_after = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  retry_after = (1 - tokens) / refill_per_second
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil(capacity / refill_per_second * 1000) + 1000)
return {allowed, tostring(retry_after)}
"""


@dataclass(frozen=True)
class Rule:
    name: str
    capacity: int
    period_seconds: float

    @property
    def refill_per_second(self) -> float:
        return self.capacity / self.period_seconds


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after_seconds: float


class _LocalBuckets:
    """Per-process token buckets (the fallback)."""

    _MAX_KEYS = 50_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def take(self, key: str, rule: Rule, now: float) -> Decision:
        with self._lock:
            if len(self._buckets) >= self._MAX_KEYS:
                self._buckets.clear()  # crude, but bounded memory matters more here
            tokens, last = self._buckets.get(key, (float(rule.capacity), now))
            tokens = min(rule.capacity, tokens + max(0.0, now - last) * rule.refill_per_second)
            if tokens >= 1:
                self._buckets[key] = (tokens - 1, now)
                return Decision(True, 0.0)
            self._buckets[key] = (tokens, now)
            return Decision(False, (1 - tokens) / rule.refill_per_second)


class RateLimiter:
    def __init__(
        self, redis_client: Redis | None, key_secret: str, *, retry_redis_after: float = 30.0
    ) -> None:
        self._redis = redis_client
        self._key_secret = key_secret.encode()
        self._local = _LocalBuckets()
        self._retry_redis_after = retry_redis_after
        self._redis_down_until = 0.0
        self._script: Any = redis_client.register_script(_BUCKET_SCRIPT) if redis_client else None

    def _key(self, rule: Rule, subject: str) -> str:
        digest = hmac.new(self._key_secret, subject.encode(), hashlib.sha256).hexdigest()[:32]
        return f"rl:{rule.name}:{digest}"

    def hit(self, rule: Rule, subject: str) -> Decision:
        """Take one token for `subject` under `rule`."""
        key = self._key(rule, subject)
        now = clock.now().timestamp()
        if self._script is not None and time.monotonic() >= self._redis_down_until:
            try:
                allowed, retry_after = self._script(
                    keys=[key], args=[rule.capacity, rule.refill_per_second, now]
                )
                return Decision(bool(int(allowed)), float(retry_after))
            except RedisError as exc:
                self._redis_down_until = time.monotonic() + self._retry_redis_after
                log.warning(
                    "rate_limit.redis_unavailable",
                    fallback="in_process",
                    retry_in_seconds=self._retry_redis_after,
                    error=type(exc).__name__,
                )
        return self._local.take(key, rule, now)

    def enforce(self, rule: Rule, subject: str) -> None:
        """Take a token or raise 429 RATE_LIMITED with Retry-After."""
        decision = self.hit(rule, subject)
        if not decision.allowed:
            retry_after = max(1, math.ceil(decision.retry_after_seconds))
            log.info("rate_limit.exceeded", rule=rule.name)
            raise AppError(
                "RATE_LIMITED",
                "Too many requests. Try again shortly.",
                429,
                details={"retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after)},
            )
