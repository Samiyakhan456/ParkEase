"""Operational endpoints: /healthz, /readyz (database required, Redis optional), /metrics."""

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import UNREACHABLE_DATABASE_URL, UNREACHABLE_REDIS_URL, make_settings


def test_healthz_is_ok(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_is_ok_with_database_and_redis(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


def test_readyz_reports_redis_degraded_not_down_when_unreachable(database_url: str) -> None:
    settings = make_settings(database_url=database_url, redis_url=UNREACHABLE_REDIS_URL)
    with TestClient(create_app(settings)) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "checks": {"database": "ok", "redis": "degraded"},
    }


def test_readyz_reports_redis_disabled_when_not_configured(database_url: str) -> None:
    settings = make_settings(database_url=database_url, redis_url="")
    with TestClient(create_app(settings)) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json()["checks"]["redis"] == "disabled"
    assert response.json()["status"] == "degraded"


def test_readyz_is_503_when_database_is_down() -> None:
    settings = make_settings(database_url=UNREACHABLE_DATABASE_URL)
    with TestClient(create_app(settings)) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["status"] == "down"
    assert response.json()["checks"]["database"] == "down"


def test_metrics_record_latency_by_route_template(client: TestClient) -> None:
    client.get("/healthz")
    client.get("/css/tokens.css")
    body = client.get("/metrics").text
    assert (
        'parkease_http_request_duration_seconds_count{method="GET",route="/healthz",status="200"}'
        in body
    )
    # Static files share one series instead of one per file.
    assert 'route="static"' in body
    assert "/css/tokens.css" not in body


def test_metrics_require_the_token_when_one_is_set(database_url: str) -> None:
    settings = make_settings(database_url=database_url, metrics_token="s3cret-token")
    with TestClient(create_app(settings)) as client:
        assert client.get("/metrics").status_code == 401
        wrong = client.get("/metrics", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401
        assert wrong.json()["error"]["code"] == "UNAUTHENTICATED"
        ok = client.get("/metrics", headers={"Authorization": "Bearer s3cret-token"})
        assert ok.status_code == 200


def test_metrics_are_not_served_in_production_without_a_token(database_url: str) -> None:
    settings = make_settings(
        database_url=database_url,
        env="production",
        jwt_secret="p" * 40,
        field_encryption_key=Fernet.generate_key().decode(),
        mock_webhook_secret="w" * 40,
        qr_secrets='{"k1": "' + "q" * 40 + '"}',
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/metrics")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    # Nor is the dev-only mock gateway (spec 11.2).
    paths = set(app.openapi()["paths"])
    assert not any(path.startswith("/api/v1/dev/") for path in paths)
    assert "/api/v1/webhooks/payments/{provider_name}" in paths
