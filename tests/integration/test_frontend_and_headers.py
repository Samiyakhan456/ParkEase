"""The static frontend is served at / with security headers (spec 15.1, 16.3)."""

from fastapi.testclient import TestClient


def test_landing_page_is_served_at_the_root(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "ParkEase" in response.text


def test_static_assets_are_served(client: TestClient) -> None:
    response = client.get("/css/tokens.css")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def test_pages_get_a_strict_content_security_policy(client: TestClient) -> None:
    headers = client.get("/").headers
    csp = headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self';" in csp
    assert "unsafe-inline" not in csp
    assert "frame-ancestors 'none'" in csp
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_api_errors_carry_security_headers_too(client: TestClient) -> None:
    headers = client.get("/api/v1/missing").headers
    assert "Content-Security-Policy" in headers
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_swagger_ui_gets_its_own_policy_and_loads(client: TestClient) -> None:
    response = client.get("/docs")
    assert response.status_code == 200
    assert "cdn.jsdelivr.net" in response.headers["Content-Security-Policy"]
    assert client.get("/openapi.json").json()["info"]["title"] == "ParkEase API"
