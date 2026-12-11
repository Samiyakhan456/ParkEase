"""Redis client. Redis is optional: it speeds things up but is never the source of truth,
and every flow keeps working without it (spec section 13).

Every command is timed (`parkease_redis_command_duration_seconds`), failures are counted, and
`parkease_redis_up` says whether the last command worked (spec 16.4: Redis hit/miss, latency
and availability). `RedisGuard` is how the newer callers reach Redis: after a failure it stops
trying for a while, so a dead Redis costs one short timeout, not one per request.
"""

import time
from typing import Any, Literal

import redis
from redis.client import Pipeline

from app.core.logging import get_logger
from app.core.metrics import REDIS_COMMANDS, REDIS_ERRORS, REDIS_UP

log = get_logger("app.redis")

RedisStatus = Literal["ok", "degraded", "disabled"]


def _observe(command: str, started: float, error: BaseException | None) -> None:
    REDIS_COMMANDS.labels(command).observe(time.perf_counter() - started)
    if error is None:
        REDIS_UP.set(1)
    else:
        REDIS_ERRORS.labels(command).inc()
        if isinstance(error, (redis.ConnectionError, redis.TimeoutError, OSError)):
            REDIS_UP.set(0)


class TimedPipeline(Pipeline):
    def execute(self, raise_on_error: bool = True) -> list[Any]:
        started, error = time.perf_counter(), None
        try:
            return super().execute(raise_on_error)
        except BaseException as exc:
            error = exc
            raise
        finally:
            _observe("PIPELINE", started, error)


class TimedRedis(redis.Redis):
    def execute_command(self, *args: Any, **options: Any) -> Any:
        started, error = time.perf_counter(), None
        try:
            return super().execute_command(*args, **options)  # type: ignore[no-untyped-call]
        except BaseException as exc:
            error = exc
            raise
        finally:
            _observe(str(args[0]).upper() if args else "?", started, error)

    def pipeline(self, transaction: bool = True, shard_hint: Any = None) -> TimedPipeline:
        return TimedPipeline(self.connection_pool, self.response_callbacks, transaction, shard_hint)


def make_redis(redis_url: str) -> "redis.Redis | None":
    if not redis_url:
        return None
    return TimedRedis.from_url(
        redis_url, socket_timeout=0.5, socket_connect_timeout=0.5, health_check_interval=30
    )


def redis_status(client: "redis.Redis | None") -> RedisStatus:
    if client is None:
        return "disabled"
    try:
        client.ping()
    except (redis.RedisError, OSError):
        return "degraded"
    return "ok"


class RedisGuard:
    """An optional Redis client that may fail. `client()` is None while Redis is off, and for
    `retry_after` seconds after a failure; callers then take their database path."""

    def __init__(self, client: "redis.Redis | None", *, name: str, retry_after: float = 30.0):
        self._redis = client
        self._name = name
        self._retry_after = retry_after
        self._down_until = 0.0

    def client(self) -> "redis.Redis | None":
        if self._redis is None or time.monotonic() < self._down_until:
            return None
        return self._redis

    def failed(self, operation: str, exc: Exception) -> None:
        self._down_until = time.monotonic() + self._retry_after
        log.warning(
            "redis.unavailable",
            user=self._name,
            operation=operation,
            error=type(exc).__name__,
            retry_in_seconds=self._retry_after,
        )
