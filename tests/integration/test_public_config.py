"""`GET /api/v1/config/public` (spec 14.3) and the search settings behind it."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from tests.conftest import make_settings


def test_public_config_gives_the_map_and_search_defaults(client: TestClient) -> None:
    response = client.get("/api/v1/config/public")
    assert response.status_code == 200
    assert response.json() == {
        "currency": "INR",
        "map": {"center_latitude": 19.076, "center_longitude": 72.8777, "zoom": 13},
        "search": {
            "default_radius_m": 1000,
            "max_radius_m": 20000,
            "max_bbox_degrees": 1.0,
            "max_page_size": 100,
        },
        "place_search_enabled": False,
    }


def test_public_config_follows_the_settings(settings: Settings) -> None:
    custom = settings.model_copy(
        update={"map_center_lat": 28.6139, "map_center_lng": 77.209, "geocoder": "nominatim"}
    )
    with TestClient(create_app(custom)) as client:
        body = client.get("/api/v1/config/public").json()
    assert body["map"]["center_latitude"] == 28.6139
    assert body["place_search_enabled"] is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"search_default_radius_m": 25_000},  # above the maximum
        {"nearby_cache_ttl_seconds": 29},  # spec 2.3: 30-120 s
        {"nearby_cache_ttl_seconds": 121},
        {"map_center_lat": 91},
        {"search_max_bbox_degrees": 0},
    ],
)
def test_search_settings_are_validated(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**overrides)
