"""Gate 2 exit criterion: host -> verified -> active listing, end to end through the API."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from tests.factories import (
    VERIFICATION_DETAILS,
    bearer,
    create_listing,
    create_user,
    image_bytes,
    moderate,
    review,
    upload_document,
)

API = "/api/v1"


def test_g2_host_verified_active_listing_flow(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    admin = bearer(settings, create_user(session_factory, roles=("ADMIN",)))
    driver_id = create_user(session_factory, phone_verified=True)
    headers = bearer(settings, driver_id)

    # A driver cannot list a space yet.
    assert client.post(f"{API}/listings", headers=headers, json={}).status_code == 403

    # HOST-F1: opting in grants HOST.
    host = client.post(f"{API}/hosts", headers=headers)
    assert host.status_code == 201
    host_id = host.json()["id"]
    assert host.json()["verification_status"] == "NOT_SUBMITTED"
    assert client.get(f"{API}/users/me", headers=headers).json()["roles"] == ["DRIVER", "HOST"]

    # A draft listing is allowed before verification (HOST-R1) but cannot go live.
    listing = create_listing(client, headers)
    assert listing["is_active"] is False
    assert listing["verification_status"] == "PENDING"
    refused = client.post(f"{API}/listings/{listing['id']}/activate", headers=headers)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "HOST_NOT_VERIFIED"

    photo = client.post(
        f"{API}/listings/{listing['id']}/images",
        headers=headers,
        files={"file": ("spot.jpg", image_bytes(), "image/jpeg")},
    )
    assert photo.status_code == 201
    assert client.get(photo.json()["url"]).status_code == 200

    # Documents and details, then submission.
    upload_document(client, headers, "IDENTITY")
    submitted = client.put(
        f"{API}/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS
    )
    assert submitted.status_code == 200
    assert submitted.json()["verification_status"] == "PENDING"
    assert submitted.json()["missing_for_submission"] == []

    # The admin queue shows it; the admin reviews and verifies.
    queue = client.get(f"{API}/admin/hosts?status=PENDING", headers=admin).json()
    assert [item["id"] for item in queue["items"]] == [host_id]
    review(client, admin, host_id, "start_review")
    verified = review(client, admin, host_id, "verify")
    assert verified["verification_status"] == "VERIFIED"
    assert verified["can_publish_listings"] is True

    # The listing is still invisible to the public until approved and switched on.
    assert client.get(f"{API}/listings/{listing['id']}").status_code == 404
    moderate(client, admin, listing["id"], "verify")
    live = client.post(f"{API}/listings/{listing['id']}/activate", headers=headers)
    assert live.status_code == 200
    assert live.json()["is_live"] is True

    public = client.get(f"{API}/listings/{listing['id']}")
    assert public.status_code == 200
    assert public.json()["is_live"] is True
    assert public.json()["images"][0]["url"] == photo.json()["url"]
