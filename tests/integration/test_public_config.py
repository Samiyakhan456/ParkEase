"""`GET /api/v1/config/public` (spec 14.3) and the search settings behind it."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.platform_config import PlatformConfigEntry
from app.main import create_app
from tests.conftest import make_settings

DEFAULT_BOOKING = {
    "timezone": "Asia/Kolkata",
    "min_duration_minutes": 60,
    "hourly_max_hours": 24,
    "daily_max_days": 30,
    "monthly_max_months": 12,
    "max_advance_days": 365,
    "hold_minutes": 10,
    "cancellation": {"full_refund_hours_before": 2, "partial_refund_bps": 5000},
    "overstay": {"grace_minutes": 10, "block_minutes": 15, "fee_per_block_paise": 5000},
}
DEFAULT_HOSTING = {
    "commission_bps": 1000,
    "min_payout_paise": 10_000,
    "late_fee_host_share_bps": 8000,
}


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
        "booking": DEFAULT_BOOKING,
        "hosting": DEFAULT_HOSTING,
        "place_search_enabled": False,
    }


def test_public_booking_terms_follow_platform_config(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as session:
        session.add_all(
            [
                PlatformConfigEntry(key="reservation_ttl_minutes", value=15),
                PlatformConfigEntry(
                    key="cancellation_policy",
                    value={"full_refund_hours_before": 24, "partial_refund_bps": 2500},
                ),
                PlatformConfigEntry(key="penalty_policy", value={"grace_minutes": "soon"}),
                PlatformConfigEntry(key="commission_bps_default", value=1200),
            ]
        )
        session.commit()
    body = client.get("/api/v1/config/public").json()
    booking = body["booking"]
    assert body["hosting"]["commission_bps"] == 1200  # the Fees page shows the current rate
    assert booking["hold_minutes"] == 15
    assert booking["cancellation"] == {"full_refund_hours_before": 24, "partial_refund_bps": 2500}
    # A malformed row is ignored (and logged): the default stays in force.
    assert booking["overstay"] == DEFAULT_BOOKING["overstay"]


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
