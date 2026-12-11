"""Access endpoints (spec 8.8, 8.9, 12). HTTP only: the scanner key header, rate limits and
status codes here; every rule lives in service.py."""

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, Query, Request

from app.core.auth import Capability, Principal
from app.core.clock import UtcDatetime
from app.core.deps import (
    AdminDep,
    LocksDep,
    MetaDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
    require,
)
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.rate_limit import Rule
from app.modules.access import service
from app.modules.access.gate_controller import GateController
from app.modules.access.qr_state import QrStateCache
from app.modules.access.schemas import (
    AccessLogPage,
    DeviceCreate,
    DeviceCreated,
    DeviceResponse,
    DeviceSession,
    GateCreate,
    GateResponse,
    LogAction,
    OverrideRequest,
    QrPass,
    RevokedPass,
    RevokeRequest,
    ScanRequest,
    ScanResponse,
)
from app.modules.access.service import LogFilters, QrKeys, ScannerContext

log = get_logger("app.access")
router = APIRouter()

# Rate limits (spec 12.4, 16.3; DECISIONS D58). Scans: SCANS_PER_DEVICE_PER_MINUTE per device.
OVERRIDE_PER_USER = Rule("access_override_user", 30, 60)
PASS_PER_USER = Rule("qr_pass_user", 60, 60)
SCANNER_KEY_PER_IP = Rule("scanner_key_ip", 30, 60)  # failed key checks, per client IP

DriverDep = Annotated[Principal, Depends(require(Capability.BOOK_AND_PAY))]
HostListingsDep = Annotated[Principal, Depends(require(Capability.MANAGE_OWN_LISTINGS))]
HostBusinessDep = Annotated[Principal, Depends(require(Capability.VIEW_OWN_LISTING_BUSINESS))]
OverrideDep = Annotated[Principal, Depends(require(Capability.OVERRIDE_OWN_GATES))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


def scanner_device(
    request: Request,
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    key: Annotated[
        str | None,
        Header(alias="X-Scanner-Key", description="The scanner device's key (spec 12.4)"),
    ] = None,
) -> ScannerContext:
    try:
        device = service.device_for_key(session, key) if key else None
    finally:
        session.rollback()  # end this read before the endpoint's thread (see deps.py)
    if device is None:
        limiter.enforce(SCANNER_KEY_PER_IP, meta.ip or "unknown")
        raise AppError(
            "UNAUTHENTICATED", "This scanner key is not valid, or it was switched off.", 401
        )
    return device


ScannerDep = Annotated[ScannerContext, Depends(scanner_device)]


def get_gate_controller(request: Request) -> GateController:
    return cast(GateController, request.app.state.gate_controller)


GateControllerDep = Annotated[GateController, Depends(get_gate_controller)]


def get_qr_state(request: Request) -> QrStateCache:
    return cast(QrStateCache, request.app.state.qr_state)


QrStateDep = Annotated[QrStateCache, Depends(get_qr_state)]


# ---------- scanner devices ----------


@router.get(
    "/access/device",
    response_model=DeviceSession,
    summary="Which gate and listing this scanner key belongs to (scanner sign-in)",
)
def who_am_i(scanner: ScannerDep, session: SessionDep) -> DeviceSession:
    return service.device_session(session, scanner)


@router.post(
    "/access/scan",
    response_model=ScanResponse,
    summary="Scan a QR pass for entry or exit (QR-F2..F9, ACCESS-F1..F8)",
    description=(
        "Always 200: a refused scan is `access_granted: false` with its reason (spec 14.2). "
        "Repeating a `request_id` returns the first answer with `duplicate: true`."
    ),
)
def scan(
    data: ScanRequest,
    scanner: ScannerDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    controller: GateControllerDep,
    meta: MetaDep,
    locks: LocksDep,
    qr_state: QrStateDep,
) -> ScanResponse:
    limiter.enforce(
        Rule("access_scan_device", settings.scans_per_device_per_minute, 60),
        str(scanner.device_id),
    )
    response = service.scan(
        session,
        scanner,
        data,
        QrKeys.from_settings(settings),
        meta,
        locks=locks,
        qr_state=qr_state,
    )
    if response.access_granted and not response.duplicate:
        try:
            controller.open(scanner.gate_id)
        except Exception:  # the decision stands whatever the barrier does
            log.exception("access.gate_open_failed", gate_id=str(scanner.gate_id))
    return response


# ---------- overrides, passes, revocation ----------


@router.post(
    "/access/override",
    response_model=ScanResponse,
    summary="Let a booking in or out by hand, with a reason (QR-R7, ACCESS-F9)",
)
def override(
    data: OverrideRequest,
    principal: OverrideDep,
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
) -> ScanResponse:
    limiter.enforce(OVERRIDE_PER_USER, str(principal.user_id))
    return service.override(session, principal, data, meta)


@router.get(
    "/bookings/{booking_id}/qr",
    response_model=QrPass,
    summary="Your booking's QR pass (QR-F1); only the booking's driver sees it",
    responses={409: {"description": "The booking has no usable pass (not paid, ended, cancelled)"}},
)
def get_pass(
    booking_id: uuid.UUID,
    principal: DriverDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> QrPass:
    limiter.enforce(PASS_PER_USER, str(principal.user_id))
    return service.get_pass(session, principal, booking_id, QrKeys.from_settings(settings))


@router.post(
    "/bookings/{booking_id}/qr/revoke",
    response_model=RevokedPass,
    summary="Cancel a booking's pass (QR-F7): the listing's host or an admin, with a reason",
)
def revoke_pass(
    booking_id: uuid.UUID,
    data: RevokeRequest,
    principal: OverrideDep,
    session: SessionDep,
    settings: SettingsDep,
    meta: MetaDep,
) -> RevokedPass:
    return service.revoke_pass(
        session, principal, booking_id, data.reason, meta, settings.qr_active_kid
    )


# ---------- gates and devices (hosts) ----------


@router.post(
    "/hosts/me/gates",
    response_model=GateResponse,
    status_code=201,
    summary="Add a gate to one of your listings (verified hosts)",
)
def create_gate(
    data: GateCreate, principal: HostListingsDep, session: SessionDep, meta: MetaDep
) -> GateResponse:
    return service.create_gate(session, principal, data, meta)


@router.get(
    "/hosts/me/gates",
    response_model=list[GateResponse],
    summary="Your gates and their scanner devices (keys are never shown again)",
)
def list_my_gates(
    principal: HostListingsDep, session: SessionDep, listing_id: uuid.UUID | None = None
) -> list[GateResponse]:
    return service.list_my_gates(session, principal, listing_id)


@router.post(
    "/hosts/me/gates/{gate_id}/devices",
    response_model=DeviceCreated,
    status_code=201,
    summary="Add a scanner device; its key is in this answer only",
)
def create_device(
    gate_id: uuid.UUID,
    data: DeviceCreate,
    principal: HostListingsDep,
    session: SessionDep,
    meta: MetaDep,
) -> DeviceCreated:
    return service.create_device(session, principal, gate_id, data, meta)


@router.post(
    "/hosts/me/devices/{device_id}/revoke",
    response_model=DeviceResponse,
    summary="Switch a scanner device off; its key stops working at once",
)
def revoke_device(
    device_id: uuid.UUID, principal: HostListingsDep, session: SessionDep, meta: MetaDep
) -> DeviceResponse:
    return service.revoke_device(session, principal, device_id, meta)


# ---------- access logs ----------


def _filters(
    listing_id: uuid.UUID | None = None,
    gate_id: uuid.UUID | None = None,
    booking_id: uuid.UUID | None = None,
    action: LogAction | None = None,
    success: bool | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
) -> LogFilters:
    return LogFilters(
        listing_id=listing_id,
        gate_id=gate_id,
        booking_id=booking_id,
        action=action,
        success=success,
        since=since,
        until=until,
    )


FiltersDep = Annotated[LogFilters, Depends(_filters)]


@router.get(
    "/hosts/me/access-logs",
    response_model=AccessLogPage,
    summary="Every scan and override at your listings, newest first (ACCESS-R1)",
)
def host_access_logs(
    principal: HostBusinessDep,
    session: SessionDep,
    filters: FiltersDep,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AccessLogPage:
    return service.list_host_logs(session, principal, filters, limit, offset)


@router.get(
    "/admin/access-logs",
    response_model=AccessLogPage,
    summary="Every scan and override, newest first (admin)",
)
def admin_access_logs(
    principal: AdminDep,
    session: SessionDep,
    filters: FiltersDep,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AccessLogPage:
    return service.list_all_logs(session, filters, limit, offset)
