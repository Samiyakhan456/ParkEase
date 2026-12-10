"""Rate limiting: Redis token buckets with an in-process fallback (spec 13, 16.3, 18 item 10)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from redis import Redis

from app.core import clock
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter, Rule
from tests.conftest import TEST_REDIS_URL, UNREACHABLE_REDIS_URL

RULE = Rule("test", capacity=3, period_seconds=60)  # 3 at once, then one every 20 s


def _drain(limiter: RateLimiter, subject: str = "203.0.113.9") -> list[bool]:
    return [limiter.hit(RULE, subject).allowed for _ in range(4)]


def test_redis_bucket_allows_the_capacity_then_refills(
    redis_client: Redis, frozen_clock: datetime
) -> None:
    limiter = RateLimiter(redis_client, key_secret="k")
    assert _drain(limiter) == [True, True, True, False]
    decision = limiter.hit(RULE, "203.0.113.9")
    assert not decision.allowed
    assert decision.retry_after_seconds == pytest.approx(20)
    clock.advance(timedelta(seconds=20))
    assert limiter.hit(RULE, "203.0.113.9").allowed
    assert not limiter.hit(RULE, "203.0.113.9").allowed
    assert limiter.hit(RULE, "another-subject").allowed  # buckets are per subject


def test_buckets_are_shared_between_processes_through_redis(redis_client: Redis) -> None:
    first, second = (
        RateLimiter(redis_client, key_secret="k"),
        RateLimiter(redis_client, key_secret="k"),
    )
    assert [first.hit(RULE, "x").allowed for _ in range(3)] == [True] * 3
    assert not second.hit(RULE, "x").allowed


def test_redis_keys_never_contain_the_raw_identifier(redis_client: Redis) -> None:
    RateLimiter(redis_client, key_secret="k").hit(RULE, "asha@example.com")
    keys = [key.decode() for key in redis_client.keys("*")]
    assert len(keys) == 1
    assert keys[0].startswith("rl:test:")
    assert "asha" not in keys[0]
    assert redis_client.pttl(keys[0]) > 0  # buckets expire on their own


def test_without_redis_the_in_process_limiter_still_limits() -> None:
    assert _drain(RateLimiter(None, key_secret="k")) == [True, True, True, False]


def test_redis_outage_degrades_to_the_in_process_limiter_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    limiter = RateLimiter(
        Redis.from_url(UNREACHABLE_REDIS_URL, socket_connect_timeout=0.2), key_secret="k"
    )
    assert _drain(limiter) == [True, True, True, False]
    output = capsys.readouterr().out
    # One warning, then Redis is skipped for a while instead of timing out on every request.
    assert output.count('"event": "rate_limit.redis_unavailable"') == 1
    assert '"fallback": "in_process"' in output


def test_enforce_raises_rate_limited_with_retry_after(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, key_secret="k")
    for _ in range(3):
        limiter.enforce(RULE, "x")
    with pytest.raises(AppError) as raised:
        limiter.enforce(RULE, "x")
    assert (raised.value.code, raised.value.status_code) == ("RATE_LIMITED", 429)
    assert raised.value.headers == {"Retry-After": "20"}


def test_login_is_limited_per_identifier(client: TestClient) -> None:
    body = {"identifier": "target@example.com", "password": "guess-guess-guess"}
    statuses = [client.post("/api/v1/auth/login", json=body).status_code for _ in range(11)]
    assert statuses == [401] * 10 + [429]
    response = client.post("/api/v1/auth/login", json=body)
    assert response.json()["error"]["code"] == "RATE_LIMITED"
    assert int(response.headers["retry-after"]) >= 1


def test_registration_is_limited_per_ip(client: TestClient) -> None:
    statuses = [
        client.post(
            "/api/v1/auth/register",
            json={"name": "A", "email": f"u{i}@example.com", "password": "pass-word-123"},
        ).status_code
        for i in range(11)
    ]
    assert statuses == [201] * 10 + [429]


def test_test_redis_url_is_the_one_in_use(redis_client: Redis) -> None:
    # Guard: these tests must never flush a developer's Redis database 0.
    assert TEST_REDIS_URL.endswith("/15")
    assert redis_client.connection_pool.connection_kwargs["db"] == 15
