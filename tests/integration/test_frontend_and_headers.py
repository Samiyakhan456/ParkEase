"""The static frontend is served at / with security headers (spec 15.1, 16.3)."""

import pytest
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


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/search.html", "text/html"),
        ("/listing.html", "text/html"),
        ("/bookings.html", "text/html"),
        ("/notifications.html", "text/html"),
        ("/js/pages/notifications.js", "text/javascript"),
        ("/css/pages/notifications.css", "text/css"),
        ("/scanner/", "text/html"),
        ("/js/pages/scanner.js", "text/javascript"),
        ("/vendor/jsqr/jsQR.js", "text/javascript"),
        ("/js/pages/search.js", "text/javascript"),
        ("/vendor/leaflet/leaflet.js", "text/javascript"),
        ("/vendor/leaflet/leaflet.css", "text/css"),
        ("/vendor/leaflet/images/marker-icon.png", "image/png"),
        ("/vendor/markercluster/leaflet.markercluster.js", "text/javascript"),
    ],
)
def test_app_pages_and_map_library_are_served(
    client: TestClient, path: str, content_type: str
) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] in {
        content_type,
        "application/javascript" if content_type == "text/javascript" else content_type,
    }


def test_the_scanner_page_may_use_the_camera_but_not_the_microphone(client: TestClient) -> None:
    policy = client.get("/scanner/").headers["Permissions-Policy"]
    assert "camera=(self)" in policy
    assert "microphone=()" in policy


def test_the_policy_lets_the_map_load_openstreetmap_tiles(client: TestClient) -> None:
    csp = client.get("/search.html").headers["Content-Security-Policy"]
    assert "https://tile.openstreetmap.org" in csp
    assert "connect-src 'self'" in csp  # place search goes through our own API


def test_api_answers_are_never_stored_by_the_browser(client: TestClient) -> None:
    """Personal answers must not come back from the browser's cache (Back/Forward showed a
    read notification as unread in Gate 7)."""
    for path in ("/api/v1/notifications", "/api/v1/public/config", "/api/v1/nothing-here"):
        assert client.get(path).headers["Cache-Control"] == "no-store", path
    assert "Cache-Control" not in client.get("/search.html").headers  # pages and assets may be
