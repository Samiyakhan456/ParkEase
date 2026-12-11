"""Test data helpers. Users are inserted directly (one Argon2 hash computed per run) so tests
that only need "a driver" or "an admin" stay fast; the registration endpoint has its own tests.
Hosts and listings go through the API where their rules are under test; search tests insert
many of them directly (`insert_host`, `insert_listing`)."""

import io
import math
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import create_access_token
from app.core.config import Settings
from app.core.db import make_session_factory
from app.modules.host.models import Host
from app.modules.identity.models import User, UserRole
from app.modules.identity.passwords import hash_password
from app.modules.listing.models import ParkingSpot, ParkingSpotImage
from app.modules.payment.providers.base import ProviderEventType
from app.modules.payment.providers.mock import SIGNATURE_HEADER, MockProvider

PASSWORD = "correct-horse-battery-staple"  # test-only value
_PASSWORD_HASH = hash_password(PASSWORD)


def create_user(
    session_factory: sessionmaker[Session],
    *,
    roles: Iterable[str] = ("DRIVER",),
    status: str = "ACTIVE",
    email: str | None = None,
    phone: str | None = None,
    name: str = "Test User",
    phone_verified: bool = False,
) -> uuid.UUID:
    user_id = uuid.uuid4()
    if email is None and phone is None:
        email = f"user-{user_id.hex[:12]}@example.com"
    if phone_verified and phone is None:
        phone = "+9198" + str(user_id.int)[:8]
    with session_factory() as session:
        session.add(
            User(
                id=user_id,
                name=name,
                email=email,
                phone=phone,
                password_hash=_PASSWORD_HASH,
                status=status,
                roles=[UserRole(role=role) for role in roles],
                phone_verified_at=datetime(2026, 12, 1, tzinfo=UTC) if phone_verified else None,
                verification_status="VERIFIED" if phone_verified else "NOT_SUBMITTED",
            )
        )
        session.commit()
    return user_id


def bearer(settings: Settings, user_id: uuid.UUID) -> dict[str, str]:
    token, _ = create_access_token(user_id, settings.jwt_secret, timedelta(minutes=15))
    return {"Authorization": f"Bearer {token}"}


# ---------- direct inserts for search tests ----------

METRES_PER_DEGREE_LATITUDE = 110_650.0  # near 19 degrees north (Mumbai)


def offset(latitude: float, longitude: float, north_m: float, east_m: float) -> tuple[float, float]:
    """A point about `north_m` north and `east_m` east of the given one (good to ~0.5%)."""
    lat = latitude + north_m / METRES_PER_DEGREE_LATITUDE
    lng = longitude + east_m / (111_320.0 * math.cos(math.radians(latitude)))
    return lat, lng


def insert_host(
    session_factory: sessionmaker[Session],
    *,
    status: str = "VERIFIED",
    previously_verified: bool | None = None,
) -> uuid.UUID:
    """A host profile in any state. `previously_verified` defaults to True for VERIFIED."""
    user_id = create_user(session_factory, roles=("DRIVER", "HOST"))
    verified = status == "VERIFIED" if previously_verified is None else previously_verified
    host_id = uuid.uuid4()
    with session_factory() as session:
        session.add(
            Host(
                id=host_id,
                user_id=user_id,
                verification_status=status,
                verified_at=datetime(2026, 12, 1, tzinfo=UTC) if verified else None,
            )
        )
        session.commit()
    return host_id


def insert_listing(
    session_factory: sessionmaker[Session],
    host_id: uuid.UUID,
    latitude: float,
    longitude: float,
    *,
    photos: int = 0,
    **attributes: Any,
) -> uuid.UUID:
    """A listing, live by default (switched on and approved)."""
    values: dict[str, Any] = {
        "title": "Test space",
        "price_hourly_paise": 5000,
        "parking_type": "OPEN",
        "supported_vehicle_types": ["CAR"],
        "features": [],
        "capacity": 1,
        "is_active": True,
        "verification_status": "VERIFIED",
    }
    values.update(attributes)
    listing_id = uuid.uuid4()
    with session_factory() as session:
        spot = ParkingSpot(
            id=listing_id,
            host_id=host_id,
            location=WKTElement(f"SRID=4326;POINT({longitude} {latitude})", extended=True),
            **values,
        )
        spot.images = [
            ParkingSpotImage(storage_path=f"listings/{uuid.uuid4().hex}.jpg", position=position)
            for position in range(photos)
        ]
        session.add(spot)
        session.commit()
    return listing_id


# ---------- files ----------


def image_bytes(
    fmt: str = "JPEG", size: tuple[int, int] = (64, 48), exif: Image.Exif | None = None
) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(
        buffer, fmt, **({"exif": exif.tobytes()} if exif is not None else {})
    )
    return buffer.getvalue()


def pdf_bytes() -> bytes:
    """The smallest PDF a reader accepts."""
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF\n"
    )


# ---------- hosts and listings through the API ----------

VERIFICATION_DETAILS: dict[str, Any] = {
    "identity_number": "ABCDE1234F",
    "bank_account": {
        "account_holder_name": "Asha Rao",
        "account_number": "50100012345678",
        "ifsc": "HDFC0001234",
    },
    "ownership_declaration": True,
    "ownership_declaration_text": "I own flat 4B and its two covered parking spaces.",
}


def upload_document(
    client: TestClient, headers: dict[str, str], doc_type: str = "IDENTITY"
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/hosts/me/documents",
        headers=headers,
        data={"doc_type": doc_type},
        files={"file": ("id-card.jpg", image_bytes(), "image/jpeg")},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def submitted_host(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> tuple[uuid.UUID, dict[str, str], str]:
    """A user who registered as a host and submitted everything: (user id, headers, host id)."""
    user_id = create_user(session_factory, phone_verified=True)
    headers = bearer(settings, user_id)
    host = client.post("/api/v1/hosts", headers=headers)
    assert host.status_code == 201, host.text
    upload_document(client, headers)
    submitted = client.put(
        "/api/v1/hosts/me/verification", headers=headers, json=VERIFICATION_DETAILS
    )
    assert submitted.status_code == 200, submitted.text
    return user_id, headers, str(host.json()["id"])


def review(
    client: TestClient, admin: dict[str, str], host_id: str, action: str, **extra: str
) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/admin/hosts/{host_id}/verification",
        headers=admin,
        json={"action": action, **extra},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def verified_host(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> tuple[uuid.UUID, dict[str, str], str]:
    user_id, headers, host_id = submitted_host(client, settings, session_factory)
    review(client, admin, host_id, "start_review")
    review(client, admin, host_id, "verify")
    return user_id, headers, host_id


def listing_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "Covered spot near Bandra station",
        "description": "Basement parking, 2 minutes from the west exit.",
        "latitude": 19.0544,
        "longitude": 72.8406,
        "place_ref": "osm:way/123456",
        "formatted_address": "Hill Road, Bandra West, Mumbai 400050",
        "address_components": {"locality": "Bandra West", "city": "Mumbai"},
        "price_hourly_paise": 6000,
        "price_daily_paise": 40000,
        "parking_type": "COVERED",
        "supported_vehicle_types": ["CAR", "SUV"],
        "features": ["CCTV", "GATED_ACCESS"],
        "capacity": 2,
    }
    payload.update(overrides)
    return payload


def create_listing(client: TestClient, headers: dict[str, str], **overrides: Any) -> dict[str, Any]:
    response = client.post("/api/v1/listings", headers=headers, json=listing_payload(**overrides))
    assert response.status_code == 201, response.text
    return dict(response.json())


def moderate(
    client: TestClient, admin: dict[str, str], listing_id: str, action: str, **extra: str
) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/admin/listings/{listing_id}/moderate",
        headers=admin,
        json={"action": action, **extra},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def live_listing(
    client: TestClient,
    settings: Settings,
    session_factory: sessionmaker[Session],
    admin: dict[str, str],
) -> tuple[dict[str, str], str, dict[str, Any]]:
    """A verified host's approved, switched-on listing: (host headers, host id, listing)."""
    _, headers, host_id = verified_host(client, settings, session_factory, admin)
    listing = create_listing(client, headers)
    moderate(client, admin, listing["id"], "verify")
    activated = client.post(f"/api/v1/listings/{listing['id']}/activate", headers=headers)
    assert activated.status_code == 200, activated.text
    return headers, host_id, dict(activated.json())


# ---------- bookings ----------


def window(
    now: datetime,
    *,
    starts_in: timedelta = timedelta(days=1),
    lasts: timedelta = timedelta(hours=2),
) -> tuple[datetime, datetime]:
    start = now + starts_in
    return start, start + lasts


def booking_body(
    listing_id: uuid.UUID | str,
    start: datetime,
    end: datetime,
    *,
    booking_type: str = "HOURLY",
    vehicle_type: str = "CAR",
) -> dict[str, Any]:
    return {
        "listing_id": str(listing_id),
        "booking_type": booking_type,
        "start_time": start.isoformat(),
        "end_time": end.isoformat(),
        "vehicle_type": vehicle_type,
    }


def book(
    client: TestClient,
    headers: dict[str, str],
    listing_id: uuid.UUID | str,
    start: datetime,
    end: datetime,
    *,
    key: str | None = None,
    **options: str,
) -> Any:
    """POST /bookings with a fresh Idempotency-Key (or the given one); returns the response."""
    return client.post(
        "/api/v1/bookings",
        headers={**headers, "Idempotency-Key": key or uuid.uuid4().hex},
        json=booking_body(listing_id, start, end, **options),
    )


def owner_headers(
    settings: Settings, session_factory: sessionmaker[Session], listing_id: uuid.UUID
) -> dict[str, str]:
    """Bearer headers of the host who owns the listing."""
    with session_factory() as session:
        user_id = session.execute(
            select(Host.user_id)
            .join(ParkingSpot, ParkingSpot.host_id == Host.id)
            .where(ParkingSpot.id == listing_id)
        ).scalar_one()
    return bearer(settings, user_id)


def insert_booking(
    session_factory: sessionmaker[Session],
    listing_id: uuid.UUID,
    user_id: uuid.UUID,
    start: datetime,
    end: datetime,
    *,
    status: str = "CONFIRMED",
    slot_index: int = 1,
    amount_paise: int = 10_000,
    reserved_until: datetime | None = None,
) -> uuid.UUID:
    """A booking in any status, straight into the table (state-machine and race tests)."""
    from app.modules.booking.models import Booking

    booking_id = uuid.uuid4()
    snapshot = {
        "version": 1,
        "currency": "INR",
        "booking_type": "HOURLY",
        "rates": {"HOURLY": amount_paise},
        "unit": "hour",
        "units": 1,
        "unit_price_paise": amount_paise,
        "amount_paise": amount_paise,
        "commission_bps": 1000,
        "cancellation_policy": {"full_refund_hours_before": 2, "partial_refund_bps": 5000},
        "penalty_policy": {"grace_minutes": 10, "block_minutes": 15, "fee_per_block_paise": 5000},
        "penalty_host_share_bps": 8000,
        "entry_early_minutes": 15,
        "exit_allowance_hours": 24,
    }
    with session_factory() as session:
        session.add(
            Booking(
                id=booking_id,
                user_id=user_id,
                spot_id=listing_id,
                slot_index=slot_index,
                booking_type="HOURLY",
                start_time=start,
                end_time=end,
                status=status,
                vehicle_type="CAR",
                amount_paise=amount_paise,
                pricing_snapshot=snapshot,
                reserved_until=reserved_until,
            )
        )
        session.commit()
    return booking_id


# ---------- payments ----------


def mock_provider(client: TestClient) -> MockProvider:
    return cast(MockProvider, cast(FastAPI, client.app).state.payment_provider)


def signed_webhook(
    provider: MockProvider,
    event_type: ProviderEventType,
    transaction_id: str,
    amount_paise: int,
    *,
    currency: str = "INR",
    event_id: str | None = None,
    failure_reason: str | None = None,
) -> tuple[bytes, dict[str, str]]:
    """A webhook body signed as the mock provider signs it, and its headers."""
    body = provider.event_body(
        event_type,
        provider_transaction_id=transaction_id,
        amount_paise=amount_paise,
        currency=currency,
        event_id=event_id,
        failure_reason=failure_reason,
    )
    return body, {SIGNATURE_HEADER: provider.sign(body), "Content-Type": "application/json"}


def webhook(
    client: TestClient,
    event_type: ProviderEventType,
    transaction_id: str,
    amount_paise: int,
    **options: Any,
) -> Any:
    """POST a signed mock webhook; returns the response."""
    body, headers = signed_webhook(
        mock_provider(client), event_type, transaction_id, amount_paise, **options
    )
    return client.post("/api/v1/webhooks/payments/mock", content=body, headers=headers)


def start_payment(client: TestClient, headers: dict[str, str], booking_id: str) -> dict[str, Any]:
    """POST /payments/intents for the booking; returns the intent."""
    response = client.post(
        "/api/v1/payments/intents", headers=headers, json={"booking_id": booking_id}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def paid_booking(
    client: TestClient,
    headers: dict[str, str],
    listing_id: uuid.UUID | str,
    start: datetime,
    end: datetime,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A booking paid in full through the real webhook path: (booking, intent)."""
    created = book(client, headers, listing_id, start, end)
    assert created.status_code == 201, created.text
    intent = start_payment(client, headers, created.json()["id"])
    captured = webhook(
        client, "captured", intent["provider_transaction_id"], intent["amount_paise"]
    )
    assert captured.json() == {"status": "applied"}, captured.text
    return dict(created.json()), intent


# ---------- access ----------


def scanner_key(
    session_factory: sessionmaker[Session], listing_id: uuid.UUID, gate: str = "Main gate"
) -> str:
    """A scanner device at the listing's gate (made if needed); returns its key."""
    from app.modules.access import service as access_service

    with session_factory() as session:
        return access_service.create_scanner_for_listing(
            session, listing_id, gate, "Guard phone"
        ).api_key


def qr_pass(client: TestClient, headers: dict[str, str], booking_id: uuid.UUID | str) -> Any:
    """GET /bookings/{id}/qr; returns the response."""
    return client.get(f"/api/v1/bookings/{booking_id}/qr", headers=headers)


def qr_token(client: TestClient, headers: dict[str, str], booking_id: uuid.UUID | str) -> str:
    response = qr_pass(client, headers, booking_id)
    assert response.status_code == 200, response.text
    return str(response.json()["token"])


def scan(
    client: TestClient,
    key: str,
    token: str,
    action: str = "ENTRY",
    request_id: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    """POST /access/scan (always 200); returns the decision."""
    response = client.post(
        "/api/v1/access/scan",
        headers={"X-Scanner-Key": key},
        json={"token": token, "action": action, "request_id": str(request_id or uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


@contextmanager
def generic_plan_sessions(database_url: str) -> Iterator[sessionmaker[Session]]:
    """Sessions whose every statement is prepared and planned generically, as happens on a
    long-lived connection after about ten runs of a statement (DECISIONS D78)."""
    engine = create_engine(
        database_url,
        connect_args={"prepare_threshold": 0, "options": "-c plan_cache_mode=force_generic_plan"},
    )
    try:
        yield make_session_factory(engine)
    finally:
        engine.dispose()
