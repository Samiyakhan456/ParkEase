"""Redis client. Redis is optional: it speeds things up but is never the source of truth,
and every flow keeps working without it (spec section 13)."""

from typing import Literal

import redis

RedisStatus = Literal["ok", "degraded", "disabled"]


def make_redis(redis_url: str) -> "redis.Redis | None":
    if not redis_url:
        return None
    return redis.Redis.from_url(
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
