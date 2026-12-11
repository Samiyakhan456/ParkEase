"""QR-based access control (spec 8.8, 8.9, 12). Only this module writes `gates`,
`scanner_devices`, `qr_credentials` and `entry_logs`; booking state changes go through the
Booking module (`check_in`, `complete`).

A confirmed booking gets one QR credential (issued from the `booking.confirmed` event, or when
the driver first opens the pass). The token is signed when it is shown, never stored. A scan
follows spec 12.2 step by step, logs every attempt (ACCESS-R1) and commits the booking change,
the log row and the outbox events together (step 9).
"""

import hashlib
import secrets
import uuid
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, clock, outbox
from app.core.after_commit import after_commit
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.config import Settings
from app.core.errors import AppError
from app.core.locks import Locks
from app.core.logging import get_logger
from app.core.metrics import ACCESS_SCANS
from app.modules.access import tokens
from app.modules.access.models import EntryLog, Gate, QrCredential, ScannerDevice
from app.modules.access.qr_image import svg_data_uri
from app.modules.access.qr_state import FINAL_BOOKING_STATUSES, FinalPass, QrStateCache
from app.modules.access.schemas import (
    AccessLogEntry,
    AccessLogPage,
    DeviceCreate,
    DeviceCreated,
    DeviceResponse,
    DeviceSession,
    FailureReason,
    GateCreate,
    GateResponse,
    LateFee,
    LogAction,
    OverrideRequest,
    QrPass,
    RevokedPass,
    ScanBooking,
    ScanRequest,
    ScanResponse,
)
from app.modules.booking import service as booking_service
from app.modules.booking.service import AccessBooking
from app.modules.host import service as host_service
from app.modules.listing import service as listing_service

log = get_logger("app.access")

ACCESS_DENIED = "access.denied"  # for the Risk module's rules (Gate 8)
SCANNER_KEY_PREFIX = "pek_"
PASS_STATUSES = frozenset({"CONFIRMED", "CHECKED_IN"})  # bookings whose pass can be shown

MESSAGES: dict[str, str] = {
    "ENTRY": "Entry granted.",
    "EXIT": "Exit granted.",
    "OVERRIDE_ENTRY": "Entry granted by manual override.",
    "OVERRIDE_EXIT": "Exit granted by manual override.",
    "INVALID_SIGNATURE": "This is not a valid ParkEase pass.",
    "EXPIRED_QR": "This pass has expired.",
    "BOOKING_NOT_CONFIRMED": "This booking is not confirmed.",
    "ALREADY_CHECKED_IN": "This booking has already entered.",
    "NOT_CHECKED_IN": "This booking has not entered, so it cannot exit.",
    "BOOKING_NOT_FOUND": "There is no booking for this pass at this parking.",
    "QR_REVOKED": "This pass has been cancelled.",
    "INVALID_ACCESS_WINDOW": "It is not this booking's time to enter.",
}
# A completed booking keeps the spec's codes (BOOKING_NOT_CONFIRMED on entry, NOT_CHECKED_IN
# on exit), but the guard is told what actually happened.
ALREADY_LEFT = "This car has already left: the booking is complete."


# ---------- keys and errors ----------


@dataclass(frozen=True)
class QrKeys:
    """QR signing keys by key id; new passes use `active_kid` (spec 12.1)."""

    secrets: Mapping[str, str]
    active_kid: str

    @classmethod
    def from_settings(cls, settings: Settings) -> "QrKeys":
        return cls(settings.qr_secret_map, settings.qr_active_kid)


@dataclass(frozen=True)
class ScannerContext:
    """The device a scanner key belongs to, with its gate and listing (spec 12.4)."""

    device_id: uuid.UUID
    device_name: str
    gate_id: uuid.UUID
    gate_name: str
    listing_id: uuid.UUID


def _not_found(what: str = "Booking") -> AppError:
    return AppError("NOT_FOUND", f"{what} not found.", 404)


def _not_verified() -> AppError:
    return AppError(
        "HOST_NOT_VERIFIED", "Gates and scanners can be added once you are verified.", 403
    )


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _reference(booking_id: uuid.UUID) -> str:
    return f"PE-{str(booking_id)[:8].upper()}"


# ---------- gates and scanner devices (spec 12.4) ----------


def _device_response(device: ScannerDevice) -> DeviceResponse:
    return DeviceResponse(
        id=device.id,
        gate_id=device.gate_id,
        name=device.name,
        is_active=device.is_active,
        revoked_at=device.revoked_at,
        last_seen_at=device.last_seen_at,
        created_at=device.created_at,
    )


def _gate_responses(session: Session, gates: list[Gate]) -> list[GateResponse]:
    if not gates:
        return []
    devices = session.scalars(
        select(ScannerDevice)
        .where(ScannerDevice.gate_id.in_([gate.id for gate in gates]))
        .order_by(ScannerDevice.created_at, ScannerDevice.id)
    ).all()
    cards = listing_service.listing_cards(session, {gate.spot_id for gate in gates})
    return [
        GateResponse(
            id=gate.id,
            listing_id=gate.spot_id,
            listing_title=cards[gate.spot_id].title if gate.spot_id in cards else "",
            name=gate.name,
            is_active=gate.is_active,
            created_at=gate.created_at,
            devices=[_device_response(d) for d in devices if d.gate_id == gate.id],
        )
        for gate in gates
    ]


def _verified_standing(session: Session, principal: Principal) -> host_service.HostStanding:
    standing = host_service.get_standing_for_user(session, principal.user_id)
    if standing is None or not standing.can_publish:
        raise _not_verified()
    return standing


def _own_gate(session: Session, principal: Principal, gate_id: uuid.UUID) -> Gate:
    """The caller's gate; anyone else's answers 404."""
    gate = session.get(Gate, gate_id)
    if gate is None:
        raise _not_found("Gate")
    try:
        listing_service.own_listing(session, principal, gate.spot_id)
    except AppError as exc:
        raise _not_found("Gate") from exc
    return gate


def create_gate(
    session: Session, principal: Principal, data: GateCreate, meta: RequestMeta
) -> GateResponse:
    listing = listing_service.own_listing(session, principal, data.listing_id)
    _verified_standing(session, principal)
    gate = Gate(id=uuid.uuid4(), spot_id=listing.id, name=data.name, created_at=clock.now())
    session.add(gate)
    session.flush()
    audit.record(
        session,
        action="gate.create",
        entity_type="gate",
        entity_id=gate.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.MANAGE_OWN_LISTINGS),
        meta=meta,
        after={"listing_id": str(listing.id), "name": gate.name},
    )
    response = _gate_responses(session, [gate])[0]
    session.commit()
    return response


def list_my_gates(
    session: Session, principal: Principal, listing_id: uuid.UUID | None
) -> list[GateResponse]:
    standing = host_service.get_standing_for_user(session, principal.user_id)
    if standing is None:
        return []
    listing_ids = listing_service.listing_ids_of_host(session, standing.host_id)
    if listing_id is not None:
        listing_ids = [lid for lid in listing_ids if lid == listing_id]
    if not listing_ids:
        return []
    gates = session.scalars(
        select(Gate).where(Gate.spot_id.in_(listing_ids)).order_by(Gate.created_at, Gate.id)
    ).all()
    return _gate_responses(session, list(gates))


def create_device(
    session: Session,
    principal: Principal,
    gate_id: uuid.UUID,
    data: DeviceCreate,
    meta: RequestMeta,
) -> DeviceCreated:
    """A scanner device for the gate. Its key is returned this once and stored only as a
    hash (spec 12.4)."""
    gate = _own_gate(session, principal, gate_id)
    _verified_standing(session, principal)
    if not gate.is_active:
        raise AppError("INVALID_TRANSITION", "This gate is switched off.", 409)
    key = SCANNER_KEY_PREFIX + secrets.token_urlsafe(32)
    device = ScannerDevice(
        id=uuid.uuid4(),
        gate_id=gate.id,
        name=data.name,
        api_key_hash=hash_key(key),
        created_at=clock.now(),
    )
    session.add(device)
    session.flush()
    audit.record(
        session,
        action="scanner_device.create",
        entity_type="scanner_device",
        entity_id=device.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.MANAGE_OWN_LISTINGS),
        meta=meta,
        after={"gate_id": str(gate.id), "name": device.name},
    )
    response = DeviceCreated(**_device_response(device).model_dump(), api_key=key)
    session.commit()
    log.info("scanner_device.created", device_id=str(device.id), gate_id=str(gate.id))
    return response


def revoke_device(
    session: Session, principal: Principal, device_id: uuid.UUID, meta: RequestMeta
) -> DeviceResponse:
    """Switch a scanner device off for good: its key stops working at once."""
    device = session.get(ScannerDevice, device_id, with_for_update=True)
    if device is None:
        raise _not_found("Scanner device")
    try:
        _own_gate(session, principal, device.gate_id)
    except AppError as exc:
        raise _not_found("Scanner device") from exc
    if device.is_active:
        device.is_active = False
        device.revoked_at = clock.now()
        audit.record(
            session,
            action="scanner_device.revoke",
            entity_type="scanner_device",
            entity_id=device.id,
            actor_id=principal.user_id,
            actor_role=principal.role_for(Capability.MANAGE_OWN_LISTINGS),
            meta=meta,
            before={"is_active": True},
            after={"is_active": False},
        )
    response = _device_response(device)
    session.commit()
    return response


@dataclass(frozen=True)
class NewScanner:
    gate_id: uuid.UUID
    gate_name: str
    device_id: uuid.UUID
    api_key: str
    listing_title: str


def create_scanner_for_listing(
    session: Session, listing_id: uuid.UUID, gate_name: str, device_name: str
) -> NewScanner:
    """Operator command (`make create-scanner`): a device at the listing's gate of that name,
    creating the gate if needed. For development and demos while there is no host gates page;
    audited with no actor."""
    cards = listing_service.listing_cards(session, {listing_id})
    if listing_id not in cards:
        raise _not_found("Listing")
    gate = session.scalar(
        select(Gate).where(Gate.spot_id == listing_id, Gate.name == gate_name, Gate.is_active)
    )
    if gate is None:
        gate = Gate(id=uuid.uuid4(), spot_id=listing_id, name=gate_name, created_at=clock.now())
        session.add(gate)
        session.flush()
    key = SCANNER_KEY_PREFIX + secrets.token_urlsafe(32)
    device = ScannerDevice(
        id=uuid.uuid4(),
        gate_id=gate.id,
        name=device_name,
        api_key_hash=hash_key(key),
        created_at=clock.now(),
    )
    session.add(device)
    session.flush()
    audit.record(
        session,
        action="scanner_device.create",
        entity_type="scanner_device",
        entity_id=device.id,
        actor_id=None,
        actor_role=None,
        meta=audit.SYSTEM,
        after={"gate_id": str(gate.id), "name": device.name, "by": "operator_command"},
    )
    session.commit()
    return NewScanner(gate.id, gate.name, device.id, key, cards[listing_id].title)


def device_for_key(session: Session, key: str) -> ScannerContext | None:
    """The active device whose key this is, at an active gate; None for anything else."""
    if not key.startswith(SCANNER_KEY_PREFIX) or len(key) > 100:
        return None
    row = session.execute(
        select(ScannerDevice, Gate)
        .join(Gate, Gate.id == ScannerDevice.gate_id)
        .where(
            ScannerDevice.api_key_hash == hash_key(key),
            ScannerDevice.is_active,
            Gate.is_active,
        )
    ).first()
    if row is None:
        return None
    device, gate = row
    return ScannerContext(
        device_id=device.id,
        device_name=device.name,
        gate_id=gate.id,
        gate_name=gate.name,
        listing_id=gate.spot_id,
    )


def device_session(session: Session, scanner: ScannerContext) -> DeviceSession:
    cards = listing_service.listing_cards(session, {scanner.listing_id})
    return DeviceSession(
        device_id=scanner.device_id,
        device_name=scanner.device_name,
        gate_id=scanner.gate_id,
        gate_name=scanner.gate_name,
        listing_id=scanner.listing_id,
        listing_title=cards[scanner.listing_id].title if scanner.listing_id in cards else "",
    )


# ---------- QR credentials (spec 12.1, 12.3) ----------


def _credential_of(
    session: Session, booking_id: uuid.UUID, *, lock: bool = False
) -> QrCredential | None:
    query = select(QrCredential).where(QrCredential.booking_id == booking_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalar(query)


def _issue(session: Session, booking: AccessBooking, active_kid: str) -> QrCredential | None:
    """The booking's credential, issued now if it has none and is confirmed. One per booking
    (a unique index): a revoked pass is never replaced automatically (DECISIONS D54)."""
    existing = _credential_of(session, booking.id)
    if existing is not None or booking.status not in PASS_STATUSES:
        return existing
    credential = QrCredential(
        id=uuid.uuid4(),
        booking_id=booking.id,
        valid_from=booking.entry_opens,
        valid_until=booking.end_time + timedelta(hours=booking.exit_allowance_hours),
        kid=active_kid,
        status="ACTIVE",
        issued_at=clock.now(),
    )
    try:
        with session.begin_nested():
            session.add(credential)
            session.flush()
    except IntegrityError:  # issued at the same moment by the event handler or another tab
        return _credential_of(session, booking.id)
    booking_service.link_qr_credential(session, booking.id, credential.id)
    log.info("qr.issued", booking_id=str(booking.id), credential_id=str(credential.id))
    return credential


def issue_for_booking(session: Session, booking_id: uuid.UUID, active_kid: str) -> None:
    """`booking.confirmed` handler: QR-F1. Idempotent; runs in the dispatcher's transaction."""
    booking = booking_service.access_booking(session, booking_id)
    if booking is not None:
        _issue(session, booking, active_kid)


def _revoke(credential: QrCredential, reason: str, now: datetime) -> bool:  # True if it changed
    if credential.status == "REVOKED":
        return False
    credential.status = "REVOKED"
    credential.revoked_at = now
    credential.revoke_reason = reason
    return True


def revoke_for_cancelled_booking(session: Session, booking_id: uuid.UUID) -> None:
    """`booking.cancelled` handler: a cancelled booking's pass stops working (spec 12.3)."""
    credential = _credential_of(session, booking_id, lock=True)
    if credential is not None and _revoke(credential, "booking_cancelled", clock.now()):
        log.info("qr.revoked", booking_id=str(booking_id), reason="booking_cancelled")


def _signed_pass(session: Session, credential: QrCredential, keys: QrKeys) -> str:
    """The token for a credential. A pass signed with a key that has since been removed is
    moved to the active key, so the driver's pass keeps working after a rotation (D54)."""
    if credential.kid not in keys.secrets:
        credential.kid = keys.active_kid
        log.info("qr.rekeyed", credential_id=str(credential.id), kid=keys.active_kid)
    claims = tokens.Claims(
        booking_id=credential.booking_id,
        token_id=credential.id,
        valid_from=int(credential.valid_from.timestamp()),
        valid_until=int(credential.valid_until.timestamp()),
        kid=credential.kid,
    )
    return tokens.sign(claims, keys.secrets[credential.kid])


_NO_PASS_MESSAGES: dict[str, str] = {
    "PENDING": "Pay for this booking to get its pass.",
    "FAILED": "This booking was not paid, so it has no pass.",
    "EXPIRED": "This booking's hold ended before it was paid, so it has no pass.",
    "CANCELLED": "This booking was cancelled, so its pass no longer works.",
    "COMPLETED": "This booking has ended.",
}


def get_pass(session: Session, principal: Principal, booking_id: uuid.UUID, keys: QrKeys) -> QrPass:
    """QR-F1: the driver's own pass, and only theirs (spec 12.1)."""
    booking = booking_service.access_booking(session, booking_id)
    if booking is None or booking.user_id != principal.user_id:
        raise _not_found()
    credential = _issue(session, booking, keys.active_kid)
    if credential is None or booking.status not in PASS_STATUSES:
        session.commit()
        raise AppError(
            "BOOKING_NOT_CONFIRMED",
            _NO_PASS_MESSAGES.get(booking.status, "This booking has no pass."),
            409,
            details={"status": booking.status},
        )
    if credential.status == "REVOKED":
        session.commit()
        raise AppError(
            "QR_REVOKED",
            "This pass was cancelled. Ask the parking's host for help.",
            409,
            details={"reason": credential.revoke_reason},
        )
    token = _signed_pass(session, credential, keys)
    response = QrPass(
        booking_id=booking.id,
        token=token,
        qr_svg=svg_data_uri(token),
        valid_from=credential.valid_from,
        valid_until=credential.valid_until,
        entry_opens=booking.entry_opens,
        entry_closes=booking.end_time,
    )
    session.commit()
    return response


def _acting_capability(
    session: Session, principal: Principal, listing_id: uuid.UUID
) -> Capability | None:
    """ADMINISTER for an admin, OVERRIDE_OWN_GATES for the listing's host, else None."""
    if principal.can(Capability.ADMINISTER):
        return Capability.ADMINISTER
    if principal.can(Capability.OVERRIDE_OWN_GATES):
        standing = host_service.get_standing_for_user(session, principal.user_id)
        if standing is not None and listing_service.host_id_of(session, listing_id) == (
            standing.host_id
        ):
            return Capability.OVERRIDE_OWN_GATES
    return None


def revoke_pass(
    session: Session,
    principal: Principal,
    booking_id: uuid.UUID,
    reason: str,
    meta: RequestMeta,
    active_kid: str,
) -> RevokedPass:
    """QR-F7: the listing's host or an admin cancels a booking's pass (spec 12.3). A booking
    without a credential yet gets a revoked one, so no pass is issued later."""
    booking = booking_service.access_booking(session, booking_id)
    capability = (
        _acting_capability(session, principal, booking.listing_id) if booking is not None else None
    )
    if booking is None or capability is None:
        raise _not_found()
    _issue(session, booking, active_kid)
    credential = _credential_of(session, booking.id, lock=True)
    if credential is None:
        raise AppError(
            "BOOKING_NOT_CONFIRMED",
            _NO_PASS_MESSAGES.get(booking.status, "This booking has no pass."),
            409,
            details={"status": booking.status},
        )
    now = clock.now()
    if _revoke(credential, reason, now):
        audit.record(
            session,
            action="qr.revoke",
            entity_type="booking",
            entity_id=booking.id,
            actor_id=principal.user_id,
            actor_role=principal.role_for(capability),
            meta=meta,
            before={"pass": "ACTIVE"},
            after={"pass": "REVOKED", "reason": reason},
        )
        log.info("qr.revoked", booking_id=str(booking.id), reason="revoked_by_staff")
    response = RevokedPass(
        booking_id=booking.id,
        status="REVOKED",
        revoked_at=credential.revoked_at or now,
        revoke_reason=credential.revoke_reason or reason,
    )
    session.commit()
    return response


# ---------- scans (spec 12.2) and overrides (spec 12.3) ----------


def _scan_booking(session: Session, booking: AccessBooking) -> ScanBooking:
    cards = listing_service.listing_cards(session, {booking.listing_id})
    card = cards.get(booking.listing_id)
    return ScanBooking(
        id=booking.id,
        reference=_reference(booking.id),
        spot_title=card.title if card is not None else "",
        start=booking.start_time,
        end=booking.end_time,
        vehicle_type=booking.vehicle_type,
    )


@dataclass
class _Attempt:
    """One scan or override being decided, and what its log row will say."""

    action: LogAction
    listing_id: uuid.UUID
    request_id: str
    gate_id: uuid.UUID | None = None
    scanner_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None
    override_reason: str | None = None
    booking_id: uuid.UUID | None = None
    token_id: uuid.UUID | None = None
    shown: ScanBooking | None = None


def _log(
    session: Session,
    attempt: _Attempt,
    response: ScanResponse,
    now: datetime,
    *,
    reason: FailureReason | None,
) -> None:
    session.add(
        EntryLog(
            booking_id=attempt.booking_id,
            spot_id=attempt.listing_id,
            gate_id=attempt.gate_id,
            scanner_id=attempt.scanner_id,
            actor_user_id=attempt.actor_user_id,
            scanned_at=now,
            action=attempt.action,
            success=reason is None,
            reason_if_failed=reason,
            token_id=attempt.token_id,
            request_id=attempt.request_id,
            override_reason=attempt.override_reason,
            response=response.model_dump(mode="json"),
        )
    )
    session.flush()


def _deny(
    session: Session,
    attempt: _Attempt,
    reason: FailureReason,
    now: datetime,
    *,
    message: str | None = None,
) -> ScanResponse:
    """Log a refused attempt (ACCESS-R1) and say why."""
    response = ScanResponse(
        access_granted=False,
        action=attempt.action,
        reason=reason,
        message=message or MESSAGES[reason],
        booking=attempt.shown,
    )
    _log(session, attempt, response, now, reason=reason)
    outbox.publish(
        session,
        ACCESS_DENIED,
        {
            "reason": reason,
            "action": attempt.action,
            "listing_id": str(attempt.listing_id),
            "booking_id": str(attempt.booking_id) if attempt.booking_id else None,
            "scanner_id": str(attempt.scanner_id) if attempt.scanner_id else None,
            "token_id": str(attempt.token_id) if attempt.token_id else None,
        },
    )
    return response


def _grant(
    session: Session, attempt: _Attempt, booking: AccessBooking, now: datetime
) -> ScanResponse:
    late = None
    if attempt.action in ("EXIT", "OVERRIDE_EXIT"):
        late = LateFee(minutes=booking.late_minutes, fee_paise=booking.late_fee_paise)
    response = ScanResponse(
        access_granted=True,
        action=attempt.action,
        message=MESSAGES[attempt.action],
        booking=attempt.shown,
        late=late,
    )
    _log(session, attempt, response, now, reason=None)
    return response


def _replay(session: Session, scanner: ScannerContext, request_id: str) -> EntryLog | None:
    """The first logged answer to this scanner's request id (spec 12.2 step 1)."""
    return session.scalar(
        select(EntryLog)
        .where(
            EntryLog.scanner_id == scanner.device_id,
            EntryLog.request_id == request_id,
            or_(
                EntryLog.reason_if_failed.is_(None),
                EntryLog.reason_if_failed != "DUPLICATE_REQUEST",
            ),
        )
        .order_by(EntryLog.id)
        .limit(1)
    )


def _decide_scan(
    session: Session,
    scanner: ScannerContext,
    data: ScanRequest,
    keys: QrKeys,
    attempt: _Attempt,
    now: datetime,
    meta: RequestMeta,
    held: ExitStack,
    locks: Locks | None,
    qr_state: QrStateCache | None,
) -> ScanResponse:
    # Steps 2-3: a token we signed, or INVALID_SIGNATURE (malformed ones too, booking NULL).
    try:
        claims = tokens.verify(data.token, keys.secrets)
    except tokens.InvalidToken:
        return _deny(session, attempt, "INVALID_SIGNATURE", now)
    attempt.token_id = claims.token_id
    # The pass and its booking: from Redis when the pass reached a final state (spec 13
    # `qr:{credentialId}`), otherwise from the database.
    final = qr_state.get(claims.token_id) if qr_state is not None else None
    if final is not None and final.booking.id != claims.booking_id:
        final = None
    booking: AccessBooking | None
    if final is not None:
        booking, revoked = final.booking, final.revoked
    else:
        credential = session.get(QrCredential, claims.token_id)
        booking = None
        if credential is not None and credential.booking_id == claims.booking_id:
            booking = booking_service.access_booking(session, credential.booking_id)
        revoked = credential is not None and credential.status == "REVOKED"
        settled = booking is not None and (revoked or booking.status in FINAL_BOOKING_STATUSES)
        if qr_state is not None and booking is not None and settled:
            state = FinalPass(booking=booking, revoked=revoked)
            remember = partial(qr_state.remember, claims.token_id, state, claims.valid_until)
            after_commit(session, remember)
    here = booking is not None and booking.listing_id == scanner.listing_id
    if here and booking is not None:
        # Only a booking at this listing is named in its log (ACCESS-R3): another host's
        # logs never learn that a booking elsewhere exists.
        attempt.booking_id = booking.id
        attempt.shown = _scan_booking(session, booking)
    # Step 4 (QR-R5).
    if now.timestamp() > claims.valid_until:
        return _deny(session, attempt, "EXPIRED_QR", now)
    # Step 5. Another listing's booking reads as not found (ACCESS-R3), checked before
    # revocation so a pass from elsewhere reveals nothing (DECISIONS D55).
    if booking is None or not here:
        attempt.shown = None
        return _deny(session, attempt, "BOOKING_NOT_FOUND", now)
    if revoked:  # QR-R9
        return _deny(session, attempt, "QR_REVOKED", now)
    if final is not None:  # COMPLETED or CANCELLED never change: steps 7-8 only refuse
        return _apply(session, attempt, booking, now, meta=meta, window=True)
    # Step 6: one scan of a booking at a time (the Redis lock is best effort, spec 13; the
    # row lock decides).
    if locks is not None:
        held.enter_context(
            locks.hold(f"entry_lock:{booking.id}", lease_seconds=5.0, wait_seconds=1.0)
        )
    locked = booking_service.access_booking(session, booking.id, lock=True)
    if locked is None:  # bookings are never deleted
        raise RuntimeError(f"booking {booking.id} vanished")
    return _apply(session, attempt, locked, now, meta=meta, window=True)


def _apply(
    session: Session,
    attempt: _Attempt,
    booking: AccessBooking,
    now: datetime,
    *,
    meta: RequestMeta,
    window: bool,
    principal: Principal | None = None,
    capability: Capability = Capability.BOOK_AND_PAY,
) -> ScanResponse:
    """Steps 7-8 on the locked booking. `window` is off for overrides (QR-R7)."""
    if principal is None:
        actor = "scanner"
    else:
        actor = "admin" if capability == Capability.ADMINISTER else "host"
    entry = attempt.action in ("ENTRY", "OVERRIDE_ENTRY")
    left = ALREADY_LEFT if booking.status == "COMPLETED" else None
    if entry:
        if booking.status == "CHECKED_IN":  # QR-R6
            return _deny(session, attempt, "ALREADY_CHECKED_IN", now)
        if booking.status != "CONFIRMED":  # QR-R1
            return _deny(session, attempt, "BOOKING_NOT_CONFIRMED", now, message=left)
        if window and not booking.entry_opens <= now <= booking.end_time:  # QR-R2
            return _deny(session, attempt, "INVALID_ACCESS_WINDOW", now)
    else:
        override_exit = attempt.action == "OVERRIDE_EXIT" and booking.status == "CONFIRMED"
        if booking.status != "CHECKED_IN" and not override_exit:  # QR-R7
            never = booking.status in booking_service.NEVER_CONFIRMED
            return _deny(
                session,
                attempt,
                "BOOKING_NOT_CONFIRMED" if never else "NOT_CHECKED_IN",
                now,
                message=left,
            )
    try:
        with session.begin_nested():
            if entry:
                changed = booking_service.check_in(
                    session,
                    booking.id,
                    actor=actor,
                    meta=meta,
                    principal=principal,
                    capability=capability,
                    reason=attempt.override_reason,
                )
            else:
                changed = booking_service.complete(
                    session,
                    booking.id,
                    actor=actor,
                    meta=meta,
                    principal=principal,
                    capability=capability,
                    reason=attempt.override_reason,
                    without_check_in=attempt.action == "OVERRIDE_EXIT",
                )
            return _grant(session, attempt, changed, now)
    except IntegrityError:
        # The partial unique index (QR-R8) caught a second success the row lock should
        # already have prevented: refuse it as the state would.
        return _deny(session, attempt, "ALREADY_CHECKED_IN" if entry else "NOT_CHECKED_IN", now)


def _lock_request(session: Session, scanner_id: uuid.UUID, request_id: str) -> None:
    """Retries of one scan wait for each other, so the second sees the first's answer."""
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"{scanner_id}:{request_id}", 0)))
    )


def scan(
    session: Session,
    scanner: ScannerContext,
    data: ScanRequest,
    keys: QrKeys,
    meta: RequestMeta = audit.SYSTEM,
    *,
    locks: Locks | None = None,
    qr_state: QrStateCache | None = None,
) -> ScanResponse:
    """POST /access/scan, in spec 12.2 order. Always an answer, never an error: a refusal is
    `access_granted: false` with its reason. Everything commits together (step 9). `locks` and
    `qr_state` are the Redis helpers of spec 13; without them (or Redis) the answer is the same.
    """
    now = clock.now()
    request_id = str(data.request_id)
    with ExitStack() as held:  # a Redis entry lock is released after the commit
        _lock_request(session, scanner.device_id, request_id)
        attempt = _Attempt(
            action=data.action,
            listing_id=scanner.listing_id,
            request_id=request_id,
            gate_id=scanner.gate_id,
            scanner_id=scanner.device_id,
        )
        original = _replay(session, scanner, request_id)
        if original is not None:  # step 1: the first answer again, and a log row saying so
            response = ScanResponse.model_validate({**(original.response or {}), "duplicate": True})
            attempt.action = original.action  # type: ignore[assignment]
            attempt.booking_id = original.booking_id
            attempt.token_id = original.token_id
            _log(session, attempt, response, now, reason="DUPLICATE_REQUEST")
            result = "duplicate"
        else:
            response = _decide_scan(
                session, scanner, data, keys, attempt, now, meta, held, locks, qr_state
            )
            result = "granted" if response.access_granted else str(response.reason)
        device = session.get(ScannerDevice, scanner.device_id)
        if device is not None:
            device.last_seen_at = now
        session.commit()
    ACCESS_SCANS.labels(data.action, result).inc()
    log.info(
        "access.scan",
        scanner_id=str(scanner.device_id),
        action=data.action,
        granted=response.access_granted,
        reason=response.reason,
        duplicate=response.duplicate,
        booking_id=str(attempt.booking_id) if attempt.booking_id else None,
    )
    return response


def override(
    session: Session, principal: Principal, data: OverrideRequest, meta: RequestMeta
) -> ScanResponse:
    """QR-R7 / ACCESS-F9: the listing's host or an admin lets a booking in or out by hand,
    with a reason. Same state rules as a scan, without the entry window; logged and
    audited (spec 12.3)."""
    booking = booking_service.access_booking(session, data.booking_id)
    capability = (
        _acting_capability(session, principal, booking.listing_id) if booking is not None else None
    )
    if booking is None or capability is None:
        raise _not_found()
    if data.gate_id is not None:
        gate = session.get(Gate, data.gate_id)
        if gate is None or gate.spot_id != booking.listing_id:
            raise _not_found("Gate")
    now = clock.now()
    credential = _credential_of(session, booking.id)
    attempt = _Attempt(
        action=data.action,
        listing_id=booking.listing_id,
        request_id=meta.request_id or uuid.uuid4().hex,
        gate_id=data.gate_id,
        actor_user_id=principal.user_id,
        override_reason=data.reason,
        booking_id=booking.id,
        token_id=credential.id if credential is not None else None,
        shown=_scan_booking(session, booking),
    )
    locked = booking_service.access_booking(session, booking.id, lock=True)
    if locked is None:
        raise RuntimeError(f"booking {booking.id} vanished")
    before = locked.status
    response = _apply(
        session,
        attempt,
        locked,
        now,
        meta=meta,
        window=False,
        principal=principal,
        capability=capability,
    )
    after = booking_service.access_booking(session, booking.id)
    audit.record(
        session,
        action="access.override",
        entity_type="booking",
        entity_id=booking.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(capability),
        meta=meta,
        before={"status": before},
        after={
            "status": after.status if after else before,
            "action": data.action,
            "granted": response.access_granted,
            "denied_because": response.reason,
            "reason": data.reason,
            "gate_id": str(data.gate_id) if data.gate_id else None,
        },
    )
    session.commit()
    ACCESS_SCANS.labels(
        data.action, "granted" if response.access_granted else str(response.reason)
    ).inc()
    log.info(
        "access.override",
        booking_id=str(booking.id),
        action=data.action,
        granted=response.access_granted,
        reason=response.reason,
    )
    return response


# ---------- access logs (spec 8.9) ----------


def _log_page(
    session: Session, conditions: list[ColumnElement[bool]], limit: int, offset: int
) -> AccessLogPage:
    total = session.scalar(select(func.count()).select_from(EntryLog).where(*conditions)) or 0
    rows = session.scalars(
        select(EntryLog).where(*conditions).order_by(EntryLog.id.desc()).limit(limit).offset(offset)
    ).all()
    return AccessLogPage(
        items=[
            AccessLogEntry(
                id=row.id,
                booking_id=row.booking_id,
                listing_id=row.spot_id,
                gate_id=row.gate_id,
                scanner_id=row.scanner_id,
                actor_user_id=row.actor_user_id,
                scanned_at=row.scanned_at,
                action=row.action,
                success=row.success,
                reason=row.reason_if_failed,
                override_reason=row.override_reason,
                request_id=row.request_id,
            )
            for row in rows
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


@dataclass(frozen=True)
class LogFilters:
    listing_id: uuid.UUID | None = None
    gate_id: uuid.UUID | None = None
    booking_id: uuid.UUID | None = None
    action: LogAction | None = None
    success: bool | None = None
    since: datetime | None = None
    until: datetime | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        checks: dict[str, Any] = {
            "spot_id": self.listing_id,
            "gate_id": self.gate_id,
            "booking_id": self.booking_id,
            "action": self.action,
            "success": self.success,
        }
        conditions = [
            getattr(EntryLog, column) == value
            for column, value in checks.items()
            if value is not None
        ]
        if self.since is not None:
            conditions.append(EntryLog.scanned_at >= self.since)
        if self.until is not None:
            conditions.append(EntryLog.scanned_at < self.until)
        return conditions


def list_host_logs(
    session: Session, principal: Principal, filters: LogFilters, limit: int, offset: int
) -> AccessLogPage:
    """Every attempt at the caller's listings, newest first."""
    standing = host_service.get_standing_for_user(session, principal.user_id)
    listing_ids = listing_service.listing_ids_of_host(session, standing.host_id) if standing else []
    if not listing_ids:
        return AccessLogPage(items=[], limit=limit, offset=offset, total=0)
    return _log_page(
        session, [EntryLog.spot_id.in_(listing_ids), *filters.conditions()], limit, offset
    )


def list_all_logs(session: Session, filters: LogFilters, limit: int, offset: int) -> AccessLogPage:
    return _log_page(session, filters.conditions(), limit, offset)


# ---------- metrics (spec 20.3, for the admin summary) ----------


@dataclass(frozen=True)
class ScanCounts:
    granted: int  # QR scans that let the car in or out
    failed: int  # QR scans refused (a repeated request is not a new attempt)


def scan_counts(session: Session, start: datetime, end: datetime) -> ScanCounts:
    qr_scans = and_(
        EntryLog.scanned_at >= start,
        EntryLog.scanned_at < end,
        EntryLog.action.in_(("ENTRY", "EXIT")),
        or_(EntryLog.reason_if_failed.is_(None), EntryLog.reason_if_failed != "DUPLICATE_REQUEST"),
    )
    granted, failed = session.execute(
        select(func.count().filter(EntryLog.success), func.count().filter(~EntryLog.success)).where(
            qr_scans
        )
    ).one()
    return ScanCounts(int(granted), int(failed))
