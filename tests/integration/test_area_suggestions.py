"""The search page's "Where?" suggestions (DECISIONS D90): `GET /search/areas` suggests areas
that have live listings, from ParkEase's own data, never from a third-party geocoder."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.rate_limit import Rule
from app.modules.geo import router as geo_router
from tests.factories import insert_host, insert_listing

API = "/api/v1"


def areas(client: TestClient, q: str) -> list[dict[str, Any]]:
    response = client.get(f"{API}/search/areas", params={"q": q})
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def labels(items: list[dict[str, Any]]) -> list[str]:
    return [item["label"] for item in items]


def place(
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    area: str,
    latitude: float,
    longitude: float,
    *,
    key: str = "area",
    postcode: str = "400001",
    **attributes: Any,
) -> uuid.UUID:
    return insert_listing(
        session_factory,
        host,
        latitude,
        longitude,
        address_components={key: area, "city": "Mumbai", "postcode": postcode},
        **attributes,
    )


@pytest.fixture
def host(session_factory: sessionmaker[Session]) -> uuid.UUID:
    return insert_host(session_factory)


def test_suggests_areas_whose_name_or_a_word_in_it_starts_with_the_text_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Andheri East", 19.11, 72.86)
    place(session_factory, host, "Andheri West", 19.13, 72.83)
    place(session_factory, host, "Bandra West", 19.06, 72.83)
    place(session_factory, host, "Powai", 19.12, 72.90)

    assert labels(areas(client, "andh")) == ["Andheri East, Mumbai", "Andheri West, Mumbai"]
    # A later word matches too, after the names that start with the text.
    assert labels(areas(client, "West")) == ["Andheri West, Mumbai", "Bandra West, Mumbai"]
    assert areas(client, "  pow  ")[0]["name"] == "Powai"
    assert areas(client, "zz") == []
    # Inside a word is not a match ("ndheri").
    assert areas(client, "ndheri") == []


def test_name_matches_come_first_then_the_areas_with_most_spaces_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Mumbai Central", 18.97, 72.82)
    for _ in range(3):
        place(session_factory, host, "Kurla", 19.07, 72.88)
    place(session_factory, host, "Sion", 19.04, 72.86)
    # "mum" matches the city of all three, but the area named "Mumbai ..." first.
    assert labels(areas(client, "mum")) == [
        "Mumbai Central, Mumbai",
        "Kurla, Mumbai",
        "Sion, Mumbai",
    ]
    assert [item["spaces"] for item in areas(client, "mum")] == [1, 3, 1]


def test_a_suggestion_is_the_average_position_of_its_live_listings_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Juhu", 19.10, 72.82)
    place(session_factory, host, "Juhu", 19.12, 72.84)
    (juhu,) = areas(client, "juhu")
    assert juhu == {
        "name": "Juhu",
        "label": "Juhu, Mumbai",
        "latitude": pytest.approx(19.11),
        "longitude": pytest.approx(72.83),
        "spaces": 2,
    }


def test_digits_match_the_pincode_and_name_it_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Bandra West", 19.06, 72.83, postcode="400050")
    place(session_factory, host, "Sion", 19.04, 72.86, postcode="400022")
    assert labels(areas(client, "40005")) == ["Bandra West, Mumbai 400050"]
    assert len(areas(client, "400")) == 2
    assert areas(client, "500") == []


def test_hosts_locality_key_counts_as_the_area_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Colaba", 18.91, 72.81, key="locality")
    assert labels(areas(client, "col")) == ["Colaba, Mumbai"]


@pytest.mark.parametrize(
    "attributes",
    [
        {"is_active": False},
        {"verification_status": "PENDING"},
        {"verification_status": "REJECTED"},
        {"verification_status": "SUSPENDED"},
    ],
)
def test_only_live_listings_suggest_an_area_LIST_R2_D90(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    attributes: dict[str, Any],
) -> None:
    place(session_factory, host, "Worli", 19.01, 72.82)
    place(session_factory, host, "Worli", 19.02, 72.82, **attributes)
    place(session_factory, host, "Wadala", 19.02, 72.86, **attributes)
    assert [(item["label"], item["spaces"]) for item in areas(client, "wo")] == [
        ("Worli, Mumbai", 1)
    ]
    assert areas(client, "wad") == []


def test_listings_of_hosts_not_in_good_standing_suggest_nothing_LIST_R2_D90(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    suspended = insert_host(session_factory, status="SUSPENDED")
    place(session_factory, suspended, "Dadar", 19.02, 72.84)
    assert areas(client, "dad") == []


def test_listings_without_an_area_are_left_out_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    insert_listing(session_factory, host, 19.0, 72.8, address_components={"city": "Mumbai"})
    insert_listing(session_factory, host, 19.0, 72.8)
    assert areas(client, "mum") == []


def test_like_wildcards_in_the_text_are_matched_literally_D90(
    client: TestClient, session_factory: sessionmaker[Session], host: uuid.UUID
) -> None:
    place(session_factory, host, "Bandra West", 19.06, 72.83)
    assert areas(client, "b_") == []
    assert areas(client, "%a") == []
    assert areas(client, "b\\") == []


@pytest.mark.parametrize("q", ["", "x", " a ", "x" * 101])
def test_text_must_be_two_to_a_hundred_characters_D90(client: TestClient, q: str) -> None:
    response = client.get(f"{API}/search/areas", params={"q": q})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_suggestions_are_limited_per_ip_D90(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(geo_router, "AREA_SUGGEST_PER_IP", Rule("area_suggest_ip_test", 2, 60))
    statuses = [client.get(f"{API}/search/areas", params={"q": "ab"}).status_code for _ in range(3)]
    assert statuses == [200, 200, 429]


def test_typed_text_is_never_logged_D90(
    client: TestClient,
    session_factory: sessionmaker[Session],
    host: uuid.UUID,
    capsys: pytest.CaptureFixture[str],
) -> None:
    place(session_factory, host, "Carter Road", 19.07, 72.82)
    assert areas(client, "Carter Ro")
    output = capsys.readouterr()
    assert "Carter" not in output.out + output.err
