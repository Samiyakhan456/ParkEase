"""Place lookup (DECISIONS D28): `GET /search/places` with a fake geocoder, the Nominatim
adapter against a local stand-in server, caching, the upstream limit of one request a second,
and privacy of the typed text. No test calls OpenStreetMap."""

import json
import threading
import time
import urllib.parse
from collections.abc import Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.modules.geo.geocoding import (
    DisabledGeocoder,
    GeocoderUnavailable,
    NominatimGeocoder,
    Place,
    make_geocoder,
)
from tests.conftest import make_settings

API = "/api/v1"
BANDRA = Place("Bandra West", "Bandra West, Mumbai, Maharashtra, India", 19.0596, 72.8295)


class FakeGeocoder:
    def __init__(self, places: list[Place] | None = None, fail: bool = False) -> None:
        self.places = [BANDRA] if places is None else places
        self.fail = fail
        self.calls: list[tuple[str, tuple[float, float] | None]] = []

    def search(self, query: str, *, near: tuple[float, float] | None) -> list[Place]:
        self.calls.append((query, near))
        if self.fail:
            raise GeocoderUnavailable("down")
        return self.places


@pytest.fixture
def geocoder(client: TestClient) -> FakeGeocoder:
    fake = FakeGeocoder()
    client.app.state.geocoder = fake  # type: ignore[attr-defined]
    return fake


def places(client: TestClient, **params: Any) -> Any:
    return client.get(f"{API}/search/places", params=params)


def test_places_are_found_near_the_map_centre_and_cached(
    client: TestClient, geocoder: FakeGeocoder
) -> None:
    response = places(client, q="Bandra", lat=19.07, lng=72.87)
    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {
                "name": "Bandra West",
                "label": "Bandra West, Mumbai, Maharashtra, India",
                "latitude": 19.0596,
                "longitude": 72.8295,
            }
        ]
    }
    # Same text (case and spacing aside) near the same place: answered from the cache, even
    # within the same second as the first lookup.
    assert places(client, q="  bandra ", lat=19.071, lng=72.874).json() == response.json()
    assert geocoder.calls == [("Bandra", (19.07, 72.87))]
    # A centre needs both coordinates; half of one is ignored.
    time.sleep(1.05)
    assert places(client, q="Bandra", lat=19.07).status_code == 200
    assert geocoder.calls[-1] == ("Bandra", None)


def test_place_lookups_upstream_are_limited_to_one_a_second(
    client: TestClient, geocoder: FakeGeocoder, frozen_clock: datetime
) -> None:
    assert places(client, q="Bandra").status_code == 200
    busy = places(client, q="Andheri")
    assert busy.status_code == 429
    assert busy.json()["error"]["code"] == "RATE_LIMITED"
    assert busy.headers["Retry-After"] == "1"
    assert [call[0] for call in geocoder.calls] == ["Bandra"]


def test_place_search_is_limited_per_ip(client: TestClient, geocoder: FakeGeocoder) -> None:
    statuses = [places(client, q="Bandra").status_code for _ in range(31)]
    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429
    assert len(geocoder.calls) == 1


def test_failed_lookups_are_reported_and_not_cached(
    client: TestClient, geocoder: FakeGeocoder
) -> None:
    geocoder.fail = True
    failed = places(client, q="Bandra")
    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "PROVIDER_UNAVAILABLE"
    geocoder.fail = False
    time.sleep(1.05)  # the upstream limit refills
    assert places(client, q="Bandra").status_code == 200
    assert len(geocoder.calls) == 2


def test_place_search_switched_off(client: TestClient) -> None:
    # The test settings use GEOCODER=none.
    response = places(client, q="Bandra")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "PROVIDER_UNAVAILABLE"


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"q": "a"}, "VALIDATION_ERROR"),
        ({"q": " a  "}, "VALIDATION_ERROR"),
        ({"q": "x" * 101}, "VALIDATION_ERROR"),
        ({}, "VALIDATION_ERROR"),
        ({"q": "Bandra", "lat": 95, "lng": 72}, "INVALID_LOCATION"),
        ({"q": "Bandra", "near": "me"}, "VALIDATION_ERROR"),
    ],
)
def test_place_search_validation(
    client: TestClient, geocoder: FakeGeocoder, params: dict[str, Any], code: str
) -> None:
    response = places(client, **params)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert geocoder.calls == []


def test_typed_place_text_is_never_logged(
    client: TestClient, geocoder: FakeGeocoder, capsys: pytest.CaptureFixture[str]
) -> None:
    address = "Flat 12 Sea Breeze Carter Road"
    assert places(client, q=address).status_code == 200
    output = capsys.readouterr()
    logged = output.out + output.err
    assert "geo.places_looked_up" in logged
    assert "Sea Breeze" not in logged
    assert "Carter" not in logged


# ---------- the Nominatim adapter, against a local stand-in ----------


class _Upstream(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict[str, Any]]] = []
    status: ClassVar[int] = 200
    body: ClassVar[bytes] = b"[]"
    delay: ClassVar[float] = 0.0

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        type(self).requests.append(
            {
                "path": parsed.path,
                "query": dict(urllib.parse.parse_qsl(parsed.query)),
                "user_agent": self.headers["User-Agent"],
                "language": self.headers["Accept-Language"],
            }
        )
        time.sleep(type(self).delay)
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def upstream() -> Iterator[tuple[str, type[_Upstream]]]:
    handler = type("Upstream", (_Upstream,), {"requests": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/", handler
    server.shutdown()
    server.server_close()


def nominatim(url: str, timeout: float = 2.0) -> NominatimGeocoder:
    return NominatimGeocoder(
        url, user_agent="ParkEase-test/1", country_codes="in", timeout_seconds=timeout
    )


def test_nominatim_request_follows_the_usage_policy(
    upstream: tuple[str, type[_Upstream]],
) -> None:
    url, handler = upstream
    handler.body = json.dumps(
        [
            {
                "lat": "19.0544",
                "lon": "72.8402",
                "display_name": "Bandra, Mumbai, India",
                "name": "Bandra",
            },
            {
                "lat": "19.06",
                "lon": "72.83",
                "display_name": "Linking Road, Bandra, Mumbai",
                "name": "",
            },
        ]
    ).encode()
    found = nominatim(url).search("Bandra station", near=(19.07, 72.87))
    assert found == [
        Place("Bandra", "Bandra, Mumbai, India", 19.0544, 72.8402),
        Place("Linking Road", "Linking Road, Bandra, Mumbai", 19.06, 72.83),
    ]
    (request,) = handler.requests
    assert request["path"] == "/search"
    assert request["query"] == {
        "format": "jsonv2",
        "limit": "5",
        "countrycodes": "in",
        "addressdetails": "0",
        "q": "Bandra station",
        "viewbox": "72.3700,19.5700,73.3700,18.5700",
    }
    assert request["user_agent"] == "ParkEase-test/1"
    assert request["language"] == "en"


def test_nominatim_pincodes_use_a_structured_query(
    upstream: tuple[str, type[_Upstream]],
) -> None:
    url, handler = upstream
    nominatim(url).search("400050", near=None)
    (request,) = handler.requests
    assert request["query"]["postalcode"] == "400050"
    assert "q" not in request["query"]
    assert "viewbox" not in request["query"]


@pytest.mark.parametrize(
    ("status", "body", "delay"),
    [
        (500, b"[]", 0.0),
        (200, b"not json", 0.0),
        (200, b'[{"lat": "19.0"}]', 0.0),  # missing fields
        (200, b'{"error": "x"}', 0.0),  # not a list
        (200, b"[" + b" " * (1024 * 1024 + 10) + b"]", 0.0),  # too large
        (200, b"[]", 1.0),  # slower than the timeout
    ],
)
def test_nominatim_failures_become_geocoder_unavailable(
    upstream: tuple[str, type[_Upstream]], status: int, body: bytes, delay: float
) -> None:
    url, handler = upstream
    handler.status, handler.body, handler.delay = status, body, delay
    with pytest.raises(GeocoderUnavailable):
        nominatim(url, timeout=0.3).search("Bandra", near=None)


def test_unreachable_nominatim_is_unavailable() -> None:
    with pytest.raises(GeocoderUnavailable):
        nominatim("http://127.0.0.1:9/", timeout=0.5).search("Bandra", near=None)


def test_geocoder_comes_from_settings(settings: Settings) -> None:
    assert isinstance(make_geocoder(settings), DisabledGeocoder)
    with pytest.raises(GeocoderUnavailable):
        DisabledGeocoder().search("Bandra", near=None)
    assert isinstance(make_geocoder(make_settings(geocoder="nominatim")), NominatimGeocoder)
