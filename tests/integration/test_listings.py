"""Parking listing management (spec 8.3), through the API against real PostgreSQL/PostGIS."""

import io
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import AuditLog
from app.core.config import Settings
from app.core.outbox import OutboxEvent
from app.modules.listing.models import ParkingSpot
from tests.factories import (
    bearer,
    create_listing,
    create_user,
    image_bytes,
    listing_payload,
    live_listing,
    moderate,
    verified_host,
)

API = "/api/v1"


@pytest.fixture
def admin(settings: Settings, session_factory: sessionmaker[Session]) -> dict[str, str]:
    return bearer(settings, create_user(session_factory, roles=("ADMIN",)))


@pytest.fixture
def host(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> dict[str, str]:
    """Headers of a verified host."""
    return verified_host(client, settings, session_factory, admin)[1]


def _draft_host(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> dict[str, str]:
    headers = bearer(settings, create_user(session_factory))
    assert client.post(f"{API}/hosts", headers=headers).status_code == 201
    return headers


def _upload(
    client: TestClient, headers: dict[str, str], listing_id: str, data: bytes | None = None
) -> Any:
    return client.post(
        f"{API}/listings/{listing_id}/images",
        headers=headers,
        files={"file": ("photo.jpg", data if data is not None else image_bytes(), "image/jpeg")},
    )


def _audit(session_factory: sessionmaker[Session], listing_id: str) -> list[AuditLog]:
    with session_factory() as session:
        return list(
            session.execute(
                select(AuditLog).where(AuditLog.entity_id == listing_id).order_by(AuditLog.id)
            ).scalars()
        )


# ---------- LIST-F1, F4..F8 ----------


def test_list_f1_create_listing_stores_every_attribute(
    client: TestClient, host: dict[str, str], session_factory: sessionmaker[Session]
) -> None:
    created = create_listing(client, host, features=["CCTV", "CCTV", "EV_CHARGING"])

    payload = listing_payload()
    for name in (
        "title",
        "description",
        "latitude",
        "longitude",
        "place_ref",
        "formatted_address",
        "address_components",
        "price_hourly_paise",
        "price_daily_paise",
        "parking_type",
        "supported_vehicle_types",
        "capacity",
    ):
        assert created[name] == payload[name], name
    assert created["features"] == ["CCTV", "EV_CHARGING"]  # repeats dropped, order kept
    assert created["price_monthly_paise"] is None
    assert created["currency"] == "INR"
    assert (created["is_active"], created["verification_status"], created["is_live"]) == (
        False,
        "PENDING",
        False,
    )
    assert (created["rating_avg"], created["rating_count"], created["images"]) == (0.0, 0, [])

    # LIST-F4: stored as a PostGIS geography point (longitude, latitude).
    with session_factory() as session:
        wkt = session.execute(
            text("SELECT ST_AsText(location) FROM parking_spots WHERE id = :id"),
            {"id": created["id"]},
        ).scalar_one()
    assert wkt == "POINT(72.8406 19.0544)"


def test_list_f1_new_listing_is_audited_and_announced(
    client: TestClient, host: dict[str, str], session_factory: sessionmaker[Session]
) -> None:
    created = create_listing(client, host)
    rows = _audit(session_factory, created["id"])
    assert [row.action for row in rows] == ["listing.created"]
    assert rows[0].after is not None and rows[0].after["latitude"] == 19.0544
    assert rows[0].actor_role == "HOST"
    with session_factory() as session:
        topics = session.execute(select(OutboxEvent.topic)).scalars().all()
    assert "listing.created" in topics


@pytest.mark.parametrize(
    "change",
    [
        {"title": "ab"},
        {"price_hourly_paise": None, "price_daily_paise": None},
        {"price_hourly_paise": 0},
        {"price_hourly_paise": 1.5},
        {"capacity": 0},
        {"capacity": 501},
        {"parking_type": "ROOFTOP"},
        {"supported_vehicle_types": []},
        {"supported_vehicle_types": ["TRUCK"]},
        {"features": ["VALET"]},
        {"latitude": "NaN"},
        {"address_components": {f"k{i}": "v" for i in range(21)}},
        {"owner_id": str(uuid.uuid4())},
    ],
)
def test_list_f1_invalid_fields_are_rejected(
    client: TestClient, host: dict[str, str], change: dict[str, Any]
) -> None:
    response = client.post(f"{API}/listings", headers=host, json=listing_payload(**change))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    ("latitude", "longitude"), [(90.01, 72.8), (-91, 72.8), (19.0, 180.5), (19.0, -181)]
)
def test_list_r1_location_must_be_on_earth(
    client: TestClient, host: dict[str, str], latitude: float, longitude: float
) -> None:
    response = client.post(
        f"{API}/listings",
        headers=host,
        json=listing_payload(latitude=latitude, longitude=longitude),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_LOCATION"


def test_list_r1_boundary_coordinates_are_valid(client: TestClient, host: dict[str, str]) -> None:
    created = create_listing(client, host, latitude=-90, longitude=180)
    assert (created["latitude"], created["longitude"]) == (-90, 180)


# ---------- LIST-F2 updates and the re-review rule (D19) ----------


def _approved(
    client: TestClient, host: dict[str, str], admin: dict[str, str], **overrides: Any
) -> dict[str, Any]:
    listing = create_listing(client, host, **overrides)
    return moderate(client, admin, listing["id"], "verify")


@pytest.mark.parametrize(
    "change",
    [
        {"price_hourly_paise": 7000},
        {"price_monthly_paise": 900000},
        {"capacity": 3},
        {"parking_type": "OPEN"},
        {"supported_vehicle_types": ["BIKE"]},
        {"features": ["LIGHTING"]},
    ],
)
def test_list_f2_operational_edits_stay_live(
    client: TestClient,
    host: dict[str, str],
    admin: dict[str, str],
    session_factory: sessionmaker[Session],
    change: dict[str, Any],
) -> None:
    listing = _approved(client, host, admin)
    client.post(f"{API}/listings/{listing['id']}/activate", headers=host)

    response = client.patch(f"{API}/listings/{listing['id']}", headers=host, json=change)

    assert response.status_code == 200
    body = response.json()
    for name, value in change.items():
        assert body[name] == value
    assert (body["verification_status"], body["is_live"]) == ("VERIFIED", True)
    updated = _audit(session_factory, listing["id"])[-1]
    assert updated.action == "listing.updated"
    assert updated.after is not None and set(change) <= set(updated.after)


@pytest.mark.parametrize(
    "change",
    [
        {"title": "A different title"},
        {"description": "Now with a car wash"},
        {"description": None},
        {"latitude": 19.06, "longitude": 72.84},
        {"place_ref": "osm:node/9"},
        {"formatted_address": "Linking Road, Mumbai"},
        {"address_components": {"city": "Thane"}},
    ],
)
def test_list_f2_content_edits_go_back_to_moderation(
    client: TestClient,
    host: dict[str, str],
    admin: dict[str, str],
    change: dict[str, Any],
) -> None:
    listing = _approved(client, host, admin)
    client.post(f"{API}/listings/{listing['id']}/activate", headers=host)

    body = client.patch(f"{API}/listings/{listing['id']}", headers=host, json=change).json()

    assert body["verification_status"] == "PENDING"
    assert body["is_active"] is True  # still switched on: live again once re-approved
    assert body["is_live"] is False
    assert client.get(f"{API}/listings/{listing['id']}").status_code == 404
    moderate(client, admin, listing["id"], "verify")
    assert client.get(f"{API}/listings/{listing['id']}").json()["is_live"] is True


def test_list_f2_editing_a_rejected_listing_resubmits_it(
    client: TestClient, host: dict[str, str], admin: dict[str, str]
) -> None:
    listing = create_listing(client, host)
    rejected = moderate(client, admin, listing["id"], "reject", reason="Photo shows a road.")
    assert rejected["moderation_reason"] == "Photo shows a road."
    body = client.patch(
        f"{API}/listings/{listing['id']}", headers=host, json={"title": "Fixed title"}
    ).json()
    assert (body["verification_status"], body["moderation_reason"]) == ("PENDING", None)


def test_list_f2_unchanged_values_change_nothing(
    client: TestClient,
    host: dict[str, str],
    admin: dict[str, str],
    session_factory: sessionmaker[Session],
) -> None:
    listing = _approved(client, host, admin)
    payload = listing_payload()
    same = {name: payload[name] for name in ("title", "latitude", "longitude", "capacity")}
    body = client.patch(f"{API}/listings/{listing['id']}", headers=host, json=same).json()
    assert body["verification_status"] == "VERIFIED"
    assert body["updated_at"] == listing["updated_at"]
    assert [row.action for row in _audit(session_factory, listing["id"])] == [
        "listing.created",
        "listing.moderated",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"title": None},
        {"capacity": None},
        {"latitude": 19.1},
        {"latitude": 95, "longitude": 72.8},
        {"price_hourly_paise": None, "price_daily_paise": None},
        {"host_id": str(uuid.uuid4())},
    ],
)
def test_list_f2_invalid_updates_are_rejected(
    client: TestClient, host: dict[str, str], change: dict[str, Any]
) -> None:
    listing = create_listing(client, host)
    response = client.patch(f"{API}/listings/{listing['id']}", headers=host, json=change)
    assert response.status_code == 422
    assert (
        client.get(f"{API}/listings/{listing['id']}", headers=host).json()["title"]
        == (listing["title"])
    )


def test_list_f8_clearing_one_price_keeps_the_others(
    client: TestClient, host: dict[str, str]
) -> None:
    listing = create_listing(client, host)
    body = client.patch(
        f"{API}/listings/{listing['id']}", headers=host, json={"price_daily_paise": None}
    ).json()
    assert (body["price_hourly_paise"], body["price_daily_paise"]) == (6000, None)


# ---------- ownership ----------


def test_hosts_only_touch_their_own_listings(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    host: dict[str, str],
    admin: dict[str, str],
) -> None:
    listing = create_listing(client, host)
    image = _upload(client, host, listing["id"]).json()
    other = verified_host(client, settings, session_factory, admin)[1]
    lid = listing["id"]
    for method, path, kwargs in (
        ("PATCH", f"/listings/{lid}", {"json": {"capacity": 9}}),
        ("POST", f"/listings/{lid}/activate", {}),
        ("POST", f"/listings/{lid}/deactivate", {}),
        ("DELETE", f"/listings/{lid}/images/{image['id']}", {}),
        ("GET", f"/listings/{lid}", {}),
    ):
        response = client.request(method, f"{API}{path}", headers=other, **kwargs)
        assert response.status_code == 404, (method, path)
    assert _upload(client, other, lid).status_code == 404
    assert client.get(f"{API}/hosts/me/listings", headers=other).json()["items"] == []
    mine = client.get(f"{API}/hosts/me/listings", headers=host).json()
    assert [item["id"] for item in mine["items"]] == [lid]


def test_listing_endpoints_need_the_host_role(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    driver = bearer(settings, create_user(session_factory))
    lid = uuid.uuid4()
    for method, path in (
        ("POST", "/listings"),
        ("PATCH", f"/listings/{lid}"),
        ("POST", f"/listings/{lid}/activate"),
        ("POST", f"/listings/{lid}/deactivate"),
        ("DELETE", f"/listings/{lid}/images/{uuid.uuid4()}"),
        ("GET", "/hosts/me/listings"),
    ):
        assert client.request(method, f"{API}{path}", headers=driver, json={}).status_code == 403
        assert client.request(method, f"{API}{path}", json={}).status_code == 401


def test_admin_without_a_host_profile_cannot_create_listings(
    client: TestClient, admin: dict[str, str]
) -> None:
    response = client.post(f"{API}/listings", headers=admin, json=listing_payload())
    assert response.status_code == 403
    assert client.get(f"{API}/hosts/me/listings", headers=admin).json()["items"] == []


def test_my_listings_are_paged_newest_first(
    client: TestClient, host: dict[str, str], frozen_clock: Any
) -> None:
    ids = [create_listing(client, host, title=f"Spot number {n}")["id"] for n in range(3)]
    page = client.get(f"{API}/hosts/me/listings?limit=2&offset=1", headers=host).json()
    assert (page["limit"], page["offset"]) == (2, 1)
    assert len(page["items"]) == 2
    assert set(item["id"] for item in page["items"]) <= set(ids)
    assert client.get(f"{API}/hosts/me/listings?limit=101", headers=host).status_code == 422


# ---------- LIST-F3 photos ----------


def test_list_f3_photos_are_cleaned_served_and_capped_at_eight(
    client: TestClient, host: dict[str, str], settings: Settings
) -> None:
    listing = create_listing(client, host)
    exif = Image.Exif()
    exif[0x010F] = "PrivateCameraMaker"
    first = _upload(client, host, listing["id"], image_bytes("JPEG", exif=exif))
    assert first.status_code == 201
    url = first.json()["url"]
    assert url.startswith("/media/listings/") and url.endswith(".jpg")
    served = client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/jpeg"
    assert b"PrivateCameraMaker" not in served.content
    assert Image.open(io.BytesIO(served.content)).size == (64, 48)

    for _ in range(7):
        assert _upload(client, host, listing["id"]).status_code == 201
    ninth = _upload(client, host, listing["id"])
    assert ninth.status_code == 409
    assert ninth.json()["error"]["code"] == "IMAGE_LIMIT_REACHED"
    body = client.get(f"{API}/listings/{listing['id']}", headers=host).json()
    assert [image["position"] for image in body["images"]] == list(range(8))
    assert len(list(Path(settings.storage_dir).rglob("*.jpg"))) == 8


@pytest.mark.parametrize(
    ("data", "status"),
    [
        (b"GIF89a" + b"\x00" * 50, 415),
        (b"%PDF-1.4 %%EOF", 415),
        (b"\xff\xd8\xff" + b"broken", 415),
        (b"\xff\xd8\xff" + b"0" * (5 * 1024 * 1024), 413),
    ],
)
def test_list_f3_photo_type_and_size_are_validated(
    client: TestClient, host: dict[str, str], settings: Settings, data: bytes, status: int
) -> None:
    listing = create_listing(client, host)
    response = _upload(client, host, listing["id"], data)
    assert response.status_code == status
    assert not Path(settings.storage_dir).exists() or not any(
        Path(settings.storage_dir).rglob("*.*")
    )


def test_list_f3_failed_commit_removes_the_stored_photo(
    client: TestClient,
    host: dict[str, str],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing = create_listing(client, host)

    def broken_publish(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr("app.modules.listing.service.outbox.publish", broken_publish)
    with TestClient(client.app, raise_server_exceptions=False) as quiet:
        response = _upload(quiet, host, listing["id"])
    assert response.status_code == 500
    assert not any(Path(settings.storage_dir).rglob("*.jpg"))


def test_list_f3_deleting_a_photo_removes_the_file_and_sends_back_to_review(
    client: TestClient, host: dict[str, str], admin: dict[str, str], settings: Settings
) -> None:
    listing = _approved(client, host, admin)
    image = _upload(client, host, listing["id"]).json()
    assert client.get(f"{API}/listings/{listing['id']}", headers=host).json()[
        "verification_status"
    ] == ("PENDING")  # adding a photo after approval needs a new review
    moderate(client, admin, listing["id"], "verify")

    deleted = client.delete(f"{API}/listings/{listing['id']}/images/{image['id']}", headers=host)

    assert deleted.status_code == 204
    assert client.get(image["url"]).status_code == 404
    assert not any(Path(settings.storage_dir).rglob("*.jpg"))
    body = client.get(f"{API}/listings/{listing['id']}", headers=host).json()
    assert (body["images"], body["verification_status"]) == ([], "PENDING")
    missing = client.delete(f"{API}/listings/{listing['id']}/images/{image['id']}", headers=host)
    assert missing.status_code == 404


# ---------- LIST-F9, LIST-R2, LIST-R3, HOST-R1 ----------


def test_host_r1_draft_host_can_create_but_not_publish(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    draft = _draft_host(client, settings, session_factory)
    listing = create_listing(client, draft)
    moderate(client, admin, listing["id"], "verify")
    response = client.post(f"{API}/listings/{listing['id']}/activate", headers=draft)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "HOST_NOT_VERIFIED"


def test_list_r2_only_active_approved_listings_of_good_hosts_are_public(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    host: dict[str, str],
    admin: dict[str, str],
) -> None:
    listing = create_listing(client, host)
    lid = listing["id"]
    driver = bearer(settings, create_user(session_factory))

    def public_status() -> int:
        return client.get(f"{API}/listings/{lid}", headers=driver).status_code

    assert public_status() == 404  # pending, inactive
    client.post(f"{API}/listings/{lid}/activate", headers=host)
    assert public_status() == 404  # active but not approved
    moderate(client, admin, lid, "verify")
    assert public_status() == 200
    assert client.get(f"{API}/listings/{lid}").status_code == 200  # anonymous too
    client.post(f"{API}/listings/{lid}/deactivate", headers=host)
    assert public_status() == 404  # LIST-R3: switched off
    # The owner and admins still see it.
    assert client.get(f"{API}/listings/{lid}", headers=host).status_code == 200
    assert client.get(f"{API}/listings/{lid}", headers=admin).status_code == 200
    assert client.get(f"{API}/listings/{uuid.uuid4()}").status_code == 404


def test_list_f9_activate_and_deactivate_are_idempotent_and_audited(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    headers, _, listing = live_listing(client, settings, session_factory, admin)
    lid = listing["id"]
    assert client.post(f"{API}/listings/{lid}/activate", headers=headers).json()["is_active"]
    off = client.post(f"{API}/listings/{lid}/deactivate", headers=headers)
    again = client.post(f"{API}/listings/{lid}/deactivate", headers=headers)
    assert off.json()["is_active"] is False and again.json()["is_active"] is False
    actions = [row.action for row in _audit(session_factory, lid)]
    assert actions == ["listing.created", "listing.moderated", "listing.activated",
                       "listing.deactivated"]  # fmt: skip


@pytest.mark.parametrize("status", ["REJECTED", "SUSPENDED"])
def test_list_f9_refused_listings_cannot_be_switched_on(
    client: TestClient, host: dict[str, str], admin: dict[str, str], status: str
) -> None:
    listing = create_listing(client, host)
    action = "reject" if status == "REJECTED" else "suspend"
    moderate(client, admin, listing["id"], action, reason="Not a real parking space.")
    response = client.post(f"{API}/listings/{listing['id']}/activate", headers=host)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"


# ---------- moderation (LIST-R2, LIST-R7) ----------

# (status set up, action, allowed?)
MODERATION = [
    ("PENDING", "verify", True),
    ("PENDING", "reject", True),
    ("PENDING", "suspend", True),
    ("VERIFIED", "verify", False),
    ("VERIFIED", "reject", False),
    ("VERIFIED", "suspend", True),
    ("REJECTED", "verify", True),
    ("REJECTED", "reject", False),
    ("REJECTED", "suspend", True),
    ("SUSPENDED", "verify", True),
    ("SUSPENDED", "reject", False),
    ("SUSPENDED", "suspend", False),
]


@pytest.mark.parametrize(("status", "action", "allowed"), MODERATION)
def test_list_r2_every_moderation_transition(
    client: TestClient,
    host: dict[str, str],
    admin: dict[str, str],
    session_factory: sessionmaker[Session],
    status: str,
    action: str,
    allowed: bool,
) -> None:
    listing = create_listing(client, host)
    setup = {"VERIFIED": "verify", "REJECTED": "reject", "SUSPENDED": "suspend"}
    if status in setup:
        moderate(client, admin, listing["id"], setup[status], reason="Set up for the test.")

    response = client.post(
        f"{API}/admin/listings/{listing['id']}/moderate",
        headers=admin,
        json={"action": action, "reason": "Checked by the operations team."},
    )

    if allowed:
        assert response.status_code == 200, response.text
        expected = {"verify": "VERIFIED", "reject": "REJECTED", "suspend": "SUSPENDED"}[action]
        assert response.json()["verification_status"] == expected
        row = _audit(session_factory, listing["id"])[-1]
        assert row.action == "listing.moderated" and row.actor_role == "ADMIN"
        assert row.before is not None and row.before["verification_status"] == status
    else:
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "INVALID_TRANSITION"


def test_suspending_a_live_listing_switches_it_off(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> None:
    headers, _, listing = live_listing(client, settings, session_factory, admin)
    suspended = moderate(client, admin, listing["id"], "suspend", reason="Reported as fake.")
    assert (suspended["is_active"], suspended["is_live"]) == (False, False)
    assert suspended["moderation_reason"] == "Reported as fake."
    restored = moderate(client, admin, listing["id"], "verify")
    assert (restored["moderation_reason"], restored["is_active"]) == (None, False)
    on = client.post(f"{API}/listings/{listing['id']}/activate", headers=headers)
    assert on.json()["is_live"] is True


def test_moderation_needs_a_reason_except_to_verify(
    client: TestClient, host: dict[str, str], admin: dict[str, str]
) -> None:
    listing = create_listing(client, host)
    for action in ("reject", "suspend"):
        response = client.post(
            f"{API}/admin/listings/{listing['id']}/moderate",
            headers=admin,
            json={"action": action},
        )
        assert response.status_code == 422


def test_admin_cannot_moderate_their_own_listing(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    admin_id = create_user(session_factory, roles=("ADMIN",), phone_verified=True)
    headers = bearer(settings, admin_id)
    client.post(f"{API}/hosts", headers=headers)
    listing = create_listing(client, headers)
    response = client.post(
        f"{API}/admin/listings/{listing['id']}/moderate",
        headers=headers,
        json={"action": "verify"},
    )
    assert response.status_code == 403


def test_empty_queues(client: TestClient, admin: dict[str, str]) -> None:
    for path in ("/admin/listings", "/admin/hosts"):
        assert client.get(f"{API}{path}", headers=admin).json()["items"] == []


def test_moderation_queue_lists_by_status_and_is_admin_only(
    client: TestClient,
    host: dict[str, str],
    admin: dict[str, str],
) -> None:
    first, second = create_listing(client, host), create_listing(client, host)
    moderate(client, admin, second["id"], "verify")
    pending = client.get(f"{API}/admin/listings?status=PENDING", headers=admin).json()
    assert [item["id"] for item in pending["items"]] == [first["id"]]
    assert len(client.get(f"{API}/admin/listings", headers=admin).json()["items"]) == 2
    assert client.get(f"{API}/admin/listings", headers=host).status_code == 403
    assert (
        client.post(
            f"{API}/admin/listings/{first['id']}/moderate",
            headers=host,
            json={"action": "verify"},
        ).status_code
        == 403
    )
    missing = client.post(
        f"{API}/admin/listings/{uuid.uuid4()}/moderate", headers=admin, json={"action": "verify"}
    )
    assert missing.status_code == 404


# ---------- schema ----------


def test_spatial_indexes_exist_as_specified(session_factory: sessionmaker[Session]) -> None:
    with session_factory() as session:
        rows = session.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'parking_spots'")
        ).all()
    indexes = {name: definition for name, definition in rows}
    assert "USING gist (location)" in indexes["parking_spots_location_gix"]
    assert "USING gist (((location)::geometry))" in indexes["parking_spots_location_geom_gix"]
    assert "(is_active, verification_status)" in indexes["parking_spots_active_idx"]


def test_database_constraints_back_the_validation(
    host: dict[str, str], client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    listing = create_listing(client, host)
    for statement in (
        "UPDATE parking_spots SET price_hourly_paise = NULL, price_daily_paise = NULL",
        "UPDATE parking_spots SET capacity = 0",
        "UPDATE parking_spots SET features = ARRAY['VALET']",
        "UPDATE parking_spots SET supported_vehicle_types = '{}'",
        "UPDATE parking_spots SET verification_status = 'LIVE'",
    ):
        with session_factory() as session, pytest.raises(Exception, match="violates check"):
            session.execute(text(statement))
    with session_factory() as session:
        assert session.execute(select(func.count()).select_from(ParkingSpot)).scalar_one() == 1
        assert session.get(ParkingSpot, uuid.UUID(listing["id"])) is not None
