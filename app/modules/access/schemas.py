"""Access API models (spec 8.8, 8.9, 12)."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ScanAction = Literal["ENTRY", "EXIT"]
OverrideAction = Literal["OVERRIDE_ENTRY", "OVERRIDE_EXIT"]
LogAction = Literal["ENTRY", "EXIT", "OVERRIDE_ENTRY", "OVERRIDE_EXIT"]
FailureReason = Literal[
    "INVALID_SIGNATURE",
    "EXPIRED_QR",
    "BOOKING_NOT_CONFIRMED",
    "ALREADY_CHECKED_IN",
    "NOT_CHECKED_IN",
    "BOOKING_NOT_FOUND",
    "QR_REVOKED",
    "INVALID_ACCESS_WINDOW",
    "DUPLICATE_REQUEST",
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=300)]

IDENTITY_NOTICE = (
    "Check that the vehicle matches the booking: the QR is a credential, not proof of identity."
)


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- gates and scanner devices (spec 12.4) ----------


class GateCreate(_WriteModel):
    listing_id: uuid.UUID
    name: Name = Field(description='For example "Main gate"')


class DeviceCreate(_WriteModel):
    name: Name = Field(description='For example "Guard phone 1"')


class DeviceResponse(BaseModel):
    id: uuid.UUID
    gate_id: uuid.UUID
    name: str
    is_active: bool
    revoked_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime


class DeviceCreated(DeviceResponse):
    api_key: str = Field(
        description="Shown this once and never again: the scanner sends it as X-Scanner-Key"
    )


class GateResponse(BaseModel):
    id: uuid.UUID
    listing_id: uuid.UUID
    listing_title: str
    name: str
    is_active: bool
    created_at: datetime
    devices: list[DeviceResponse]


class DeviceSession(BaseModel):
    """Who a scanner key belongs to, for the scanner page's header."""

    device_id: uuid.UUID
    device_name: str
    gate_id: uuid.UUID
    gate_name: str
    listing_id: uuid.UUID
    listing_title: str


# ---------- the driver's pass (spec 12.1) ----------


class QrPass(BaseModel):
    booking_id: uuid.UUID
    token: str = Field(description="The signed credential the QR code holds")
    qr_svg: str = Field(description="The QR code as an SVG data URI, for an <img>")
    valid_from: datetime
    valid_until: datetime
    entry_opens: datetime = Field(description="When entry is first allowed")
    entry_closes: datetime = Field(description="The booking's end: no entry after it")
    notice: str = IDENTITY_NOTICE


class RevokeRequest(_WriteModel):
    reason: Reason


class RevokedPass(BaseModel):
    booking_id: uuid.UUID
    status: Literal["REVOKED"]
    revoked_at: datetime
    revoke_reason: str


# ---------- scans and overrides (spec 12.2, 12.3) ----------


class ScanRequest(_WriteModel):
    # Up to 4 KB is accepted; the attempt is logged (never the token itself), and an
    # unreadable token is INVALID_SIGNATURE.
    token: str = Field(min_length=1, max_length=4096)
    action: ScanAction
    request_id: uuid.UUID = Field(description="A new UUID per scan; a retry repeats it")


class OverrideRequest(_WriteModel):
    booking_id: uuid.UUID
    action: OverrideAction
    reason: Reason
    gate_id: uuid.UUID | None = Field(
        default=None, description="The gate it happens at, when known"
    )


class ScanBooking(BaseModel):
    id: uuid.UUID
    reference: str = Field(description="PE- and the first 8 characters of the id")
    spot_title: str
    start: datetime
    end: datetime
    vehicle_type: str


class LateFee(BaseModel):
    minutes: Decimal = Field(description="Minutes beyond the grace period")
    fee_paise: int


class ScanResponse(BaseModel):
    access_granted: bool
    action: LogAction
    reason: FailureReason | None = None
    message: str = Field(description="What to tell the guard, in plain words")
    booking: ScanBooking | None = Field(
        default=None, description="Shown only for a booking at this gate's listing"
    )
    late: LateFee | None = Field(default=None, description="On a granted exit")
    duplicate: bool = False
    notice: str = IDENTITY_NOTICE


# ---------- access logs (spec 8.9) ----------


class AccessLogEntry(BaseModel):
    id: int
    booking_id: uuid.UUID | None
    listing_id: uuid.UUID
    gate_id: uuid.UUID | None
    scanner_id: uuid.UUID | None
    actor_user_id: uuid.UUID | None
    scanned_at: datetime
    action: LogAction
    success: bool
    reason: FailureReason | None
    override_reason: str | None
    request_id: str


class AccessLogPage(BaseModel):
    items: list[AccessLogEntry]
    limit: int
    offset: int
    total: int
