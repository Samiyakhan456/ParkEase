"""Listing service (spec 8.3): the only code that changes `parking_spots` and their photos.

A listing is live (visible to drivers, LIST-R2) when all three hold:
  * the host switched it on (`is_active`, LIST-F9; needs a VERIFIED host, HOST-R1),
  * an admin approved it (`verification_status = VERIFIED`),
  * the host is in good standing (verified, or re-verifying after a change, HOST-R3).

Moderation (DECISIONS D19): new listings wait in PENDING. After approval, edits to what a
driver relies on to find and trust the place (title, description, location, address, photos)
send it back to PENDING; price, capacity, type, vehicles and features change live.

Each public function is one business operation and one transaction (audit row and outbox
event included), except `deactivate_all_for_host`, which runs inside an outbox handler's
transaction.
"""

import uuid
from typing import Any, Literal, cast

from geoalchemy2 import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.storage import FileStorage, random_key
from app.core.uploads import CleanFile
from app.modules.host import service as host_service
from app.modules.host.service import HostStanding
from app.modules.listing.models import ParkingSpot, ParkingSpotImage
from app.modules.listing.schemas import (
    CreateListingRequest,
    Feature,
    ListingImageResponse,
    ListingPage,
    ListingResponse,
    ListingStatus,
    ParkingType,
    UpdateListingRequest,
    VehicleType,
)

log = get_logger("app.listing")

MAX_IMAGES = 8  # spec 2.3
MEDIA_URL_PREFIX = "/media"
COORDINATE_DECIMALS = 7  # about 1 cm

# Outbox topics published by this module (search caches listen from Gate 3). Ids only.
LISTING_CREATED = "listing.created"
LISTING_UPDATED = "listing.updated"
LISTING_ACTIVATED = "listing.activated"
LISTING_DEACTIVATED = "listing.deactivated"
LISTING_MODERATED = "listing.moderated"

ModerationAction = Literal["verify", "reject", "suspend"]

# Edits that send an approved (or rejected) listing back to moderation.
_REVIEWED_FIELDS = frozenset(
    {
        "title",
        "description",
        "latitude",
        "longitude",
        "place_ref",
        "formatted_address",
        "address_components",
        "images",
    }
)
_PRICE_FIELDS = ("price_hourly_paise", "price_daily_paise", "price_monthly_paise")
_MODERATION: dict[ModerationAction, tuple[frozenset[str], str]] = {
    # action: (allowed from, to)
    "verify": (frozenset({"PENDING", "REJECTED", "SUSPENDED"}), "VERIFIED"),
    "reject": (frozenset({"PENDING"}), "REJECTED"),
    "suspend": (frozenset({"PENDING", "VERIFIED", "REJECTED"}), "SUSPENDED"),
}


# ---------- errors ----------


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "Listing not found.", 404)


def _host_suspended() -> AppError:
    return AppError("FORBIDDEN", "Your host profile is suspended.", 403)


def _invalid_location() -> AppError:
    return AppError(
        "INVALID_LOCATION",
        "The location is not valid: latitude must be between -90 and 90, "
        "longitude between -180 and 180.",
        422,
    )


# ---------- helpers ----------


def _check_location(latitude: float, longitude: float) -> None:
    """LIST-R1."""
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise _invalid_location()


def _point(latitude: float, longitude: float) -> WKTElement:
    return WKTElement(
        f"SRID=4326;POINT({longitude:.{COORDINATE_DECIMALS}f} {latitude:.{COORDINATE_DECIMALS}f})",
        extended=True,
    )


def _image_response(image: ParkingSpotImage) -> ListingImageResponse:
    return ListingImageResponse(
        id=image.id, url=f"{MEDIA_URL_PREFIX}/{image.storage_path}", position=image.position
    )


def _is_live(spot: ParkingSpot, standing: HostStanding | None) -> bool:
    return (
        spot.is_active
        and spot.verification_status == "VERIFIED"
        and standing is not None
        and standing.listings_may_stay_live
    )


def to_response(spot: ParkingSpot, standing: HostStanding | None) -> ListingResponse:
    # Enumerated columns are guarded by CHECK constraints, so the casts hold.
    return ListingResponse(
        id=spot.id,
        host_id=spot.host_id,
        title=spot.title,
        description=spot.description,
        latitude=round(spot.latitude, COORDINATE_DECIMALS),
        longitude=round(spot.longitude, COORDINATE_DECIMALS),
        place_ref=spot.place_ref,
        formatted_address=spot.formatted_address,
        address_components=spot.address_components,
        price_hourly_paise=spot.price_hourly_paise,
        price_daily_paise=spot.price_daily_paise,
        price_monthly_paise=spot.price_monthly_paise,
        currency=spot.currency,
        parking_type=cast(ParkingType, spot.parking_type),
        supported_vehicle_types=cast(list[VehicleType], spot.supported_vehicle_types),
        features=cast(list[Feature], spot.features),
        capacity=spot.capacity,
        is_active=spot.is_active,
        verification_status=cast(ListingStatus, spot.verification_status),
        moderation_reason=spot.moderation_reason,
        is_live=_is_live(spot, standing),
        rating_avg=float(spot.rating_avg),
        rating_count=spot.rating_count,
        images=[_image_response(image) for image in spot.images],
        created_at=spot.created_at,
        updated_at=spot.updated_at,
    )


def _snapshot(spot: ParkingSpot, fields: set[str] | None = None) -> dict[str, Any]:
    """Plain values for audit rows (no geography objects)."""
    values: dict[str, Any] = {
        "title": spot.title,
        "description": spot.description,
        "latitude": round(spot.latitude, COORDINATE_DECIMALS),
        "longitude": round(spot.longitude, COORDINATE_DECIMALS),
        "place_ref": spot.place_ref,
        "formatted_address": spot.formatted_address,
        "address_components": spot.address_components,
        "price_hourly_paise": spot.price_hourly_paise,
        "price_daily_paise": spot.price_daily_paise,
        "price_monthly_paise": spot.price_monthly_paise,
        "parking_type": spot.parking_type,
        "supported_vehicle_types": list(spot.supported_vehicle_types),
        "features": list(spot.features),
        "capacity": spot.capacity,
        "is_active": spot.is_active,
        "verification_status": spot.verification_status,
        "moderation_reason": spot.moderation_reason,
        "images": [str(image.id) for image in spot.images],
    }
    if fields is None:
        return values
    return {name: value for name, value in values.items() if name in fields}


def _payload(spot: ParkingSpot, **extra: Any) -> dict[str, Any]:
    return {"listing_id": str(spot.id), "host_id": str(spot.host_id), **extra}


def _acting_host(session: Session, principal: Principal) -> HostStanding:
    """The caller's host profile; listings belong to host profiles, not to roles."""
    standing = host_service.get_standing_for_user(session, principal.user_id)
    if standing is None:
        raise AppError("FORBIDDEN", "Register as a host before creating listings.", 403)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    return standing


def _own_listing(
    session: Session, principal: Principal, listing_id: uuid.UUID, *, lock: bool = False
) -> tuple[ParkingSpot, HostStanding]:
    """Another host's listing answers 404, so ids cannot be probed."""
    standing = host_service.get_standing_for_user(session, principal.user_id)
    spot = session.get(ParkingSpot, listing_id, with_for_update=lock)
    if spot is None or standing is None or spot.host_id != standing.host_id:
        raise _not_found()
    return spot, standing


def _send_back_to_review(spot: ParkingSpot, changed: set[str]) -> None:
    if changed & _REVIEWED_FIELDS and spot.verification_status in {"VERIFIED", "REJECTED"}:
        spot.verification_status = "PENDING"
        spot.moderation_reason = None


def _record(
    session: Session,
    spot: ParkingSpot,
    action: str,
    actor: Principal | None,
    capability: Capability,
    meta: RequestMeta,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    """LIST-R7: every create/update/activate/deactivate/moderate action is audited."""
    audit.record(
        session,
        action=action,
        entity_type="listing",
        entity_id=spot.id,
        actor_id=None if actor is None else actor.user_id,
        actor_role=None if actor is None else actor.role_for(capability),
        meta=meta,
        before=before,
        after=after,
    )


# ---------- LIST-F1..F8 create and update ----------


def create_listing(
    session: Session, principal: Principal, data: CreateListingRequest, meta: RequestMeta
) -> ListingResponse:
    standing = _acting_host(session, principal)
    _check_location(data.latitude, data.longitude)
    spot = ParkingSpot(
        id=uuid.uuid4(),
        host_id=standing.host_id,
        title=data.title,
        description=data.description,
        location=_point(data.latitude, data.longitude),
        place_ref=data.place_ref,
        formatted_address=data.formatted_address,
        address_components=data.address_components,
        price_hourly_paise=data.price_hourly_paise,
        price_daily_paise=data.price_daily_paise,
        price_monthly_paise=data.price_monthly_paise,
        parking_type=data.parking_type,
        supported_vehicle_types=list(data.supported_vehicle_types),
        features=list(data.features),
        capacity=data.capacity,
    )
    session.add(spot)
    session.flush()
    _record(
        session,
        spot,
        "listing.created",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        None,
        _snapshot(spot),
    )
    outbox.publish(session, LISTING_CREATED, _payload(spot))
    session.commit()
    log.info("listing.created", listing_id=str(spot.id), host_id=str(spot.host_id))
    return to_response(spot, standing)


def update_listing(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    data: UpdateListingRequest,
    meta: RequestMeta,
) -> ListingResponse:
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    requested = data.model_dump(exclude_unset=True)
    before = _snapshot(spot)

    if "latitude" in requested:
        latitude, longitude = requested.pop("latitude"), requested.pop("longitude")
        _check_location(latitude, longitude)
        if (round(latitude, COORDINATE_DECIMALS), round(longitude, COORDINATE_DECIMALS)) != (
            before["latitude"],
            before["longitude"],
        ):
            spot.location = _point(latitude, longitude)
    for name, value in requested.items():
        setattr(spot, name, list(value) if isinstance(value, list) else value)
    if all(getattr(spot, name) is None for name in _PRICE_FIELDS):
        raise AppError(
            "VALIDATION_ERROR", "Keep at least one of the hourly, daily or monthly prices.", 422
        )
    # LIST-R5 (price snapshots) and LIST-R6 (capacity against booked slots) arrive with
    # bookings in Gate 4.
    session.flush()  # reloads the coordinates computed from `location`

    after = _snapshot(spot)
    changed = {name for name in after if after[name] != before[name]}
    if not changed:
        return to_response(spot, standing)
    _send_back_to_review(spot, changed)
    after = _snapshot(spot)
    fields = changed | {"verification_status", "moderation_reason"}
    _record(
        session,
        spot,
        "listing.updated",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        {name: before[name] for name in fields},
        {name: after[name] for name in fields},
    )
    outbox.publish(session, LISTING_UPDATED, _payload(spot, fields=sorted(changed)))
    session.commit()
    log.info("listing.updated", listing_id=str(spot.id), fields=sorted(changed))
    return to_response(spot, standing)


# ---------- LIST-F3 photos ----------


def add_image(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    file: CleanFile,
    storage: FileStorage,
    meta: RequestMeta,
) -> ListingImageResponse:
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    if len(spot.images) >= MAX_IMAGES:
        raise AppError(
            "IMAGE_LIMIT_REACHED", f"A listing can have at most {MAX_IMAGES} photos.", 409
        )
    before = _snapshot(spot, {"images", "verification_status"})

    key = random_key("listings", file.kind.extension)
    storage.save(key, file.data)
    try:
        image = ParkingSpotImage(
            id=uuid.uuid4(),
            storage_path=key,
            position=max((existing.position for existing in spot.images), default=-1) + 1,
        )
        spot.images.append(image)
        _send_back_to_review(spot, {"images"})
        session.flush()
        _record(
            session,
            spot,
            "listing.image_added",
            principal,
            Capability.MANAGE_OWN_LISTINGS,
            meta,
            before,
            _snapshot(spot, {"images", "verification_status"}),
        )
        outbox.publish(session, LISTING_UPDATED, _payload(spot, fields=["images"]))
        session.commit()
    except BaseException:
        session.rollback()
        storage.delete(key)
        raise
    log.info("listing.image_added", listing_id=str(spot.id), image_id=str(image.id))
    return _image_response(image)


def delete_image(
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    image_id: uuid.UUID,
    storage: FileStorage,
    meta: RequestMeta,
) -> None:
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    image = next((image for image in spot.images if image.id == image_id), None)
    if image is None:
        raise AppError("NOT_FOUND", "Photo not found.", 404)
    before = _snapshot(spot, {"images", "verification_status"})
    key = image.storage_path
    spot.images.remove(image)
    _send_back_to_review(spot, {"images"})
    session.flush()
    _record(
        session,
        spot,
        "listing.image_deleted",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        before,
        _snapshot(spot, {"images", "verification_status"}),
    )
    outbox.publish(session, LISTING_UPDATED, _payload(spot, fields=["images"]))
    session.commit()
    storage.delete(key)  # after the commit: a failed commit keeps the photo
    log.info("listing.image_deleted", listing_id=str(spot.id), image_id=str(image_id))


# ---------- LIST-F9 enable / disable ----------


def activate(
    session: Session, principal: Principal, listing_id: uuid.UUID, meta: RequestMeta
) -> ListingResponse:
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if spot.is_active:
        return to_response(spot, standing)
    if not standing.can_publish:  # HOST-R1, LIST-R2
        raise AppError(
            "HOST_NOT_VERIFIED",
            "Your host profile must be verified before a listing can go live.",
            403,
        )
    if spot.verification_status in {"REJECTED", "SUSPENDED"}:
        raise AppError(
            "INVALID_TRANSITION",
            f"A {spot.verification_status.lower()} listing cannot be switched on. "
            "Edit it and wait for approval.",
            409,
            {"verification_status": spot.verification_status},
        )
    spot.is_active = True
    session.flush()
    _record(
        session,
        spot,
        "listing.activated",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        {"is_active": False},
        {"is_active": True},
    )
    outbox.publish(session, LISTING_ACTIVATED, _payload(spot))
    session.commit()
    log.info("listing.activated", listing_id=str(spot.id))
    return to_response(spot, standing)


def deactivate(
    session: Session, principal: Principal, listing_id: uuid.UUID, meta: RequestMeta
) -> ListingResponse:
    """LIST-R3: an inactive listing takes no new bookings. Existing bookings are honoured
    (LIST-R4); the option to cancel them arrives with bookings in Gate 4."""
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if not spot.is_active:
        return to_response(spot, standing)
    spot.is_active = False
    session.flush()
    _record(
        session,
        spot,
        "listing.deactivated",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        {"is_active": True},
        {"is_active": False},
    )
    outbox.publish(session, LISTING_DEACTIVATED, _payload(spot, reason="host"))
    session.commit()
    log.info("listing.deactivated", listing_id=str(spot.id))
    return to_response(spot, standing)


# ---------- reading ----------


def get_listing(
    session: Session, principal: Principal | None, listing_id: uuid.UUID
) -> ListingResponse:
    """Anyone sees a live listing; the owner and admins also see it while it is not live."""
    spot = session.get(ParkingSpot, listing_id)
    if spot is None:
        raise _not_found()
    standing = host_service.get_standing(session, spot.host_id)
    is_owner = (
        principal is not None and standing is not None and standing.user_id == (principal.user_id)
    )
    is_admin = principal is not None and principal.can(Capability.ADMINISTER)
    if not (is_owner or is_admin or _is_live(spot, standing)):
        raise _not_found()
    return to_response(spot, standing)


def list_my_listings(
    session: Session, principal: Principal, limit: int, offset: int
) -> ListingPage:
    standing = host_service.get_standing_for_user(session, principal.user_id)
    if standing is None:
        return ListingPage(items=[], limit=limit, offset=offset)
    spots = session.execute(
        select(ParkingSpot)
        .where(ParkingSpot.host_id == standing.host_id)
        .order_by(ParkingSpot.created_at.desc(), ParkingSpot.id)
        .limit(limit)
        .offset(offset)
    ).scalars()
    return ListingPage(
        items=[to_response(spot, standing) for spot in spots], limit=limit, offset=offset
    )


# ---------- administration (LIST-R2 moderation, ADMIN-F3) ----------


def list_for_moderation(
    session: Session, status: ListingStatus | None, limit: int, offset: int
) -> ListingPage:
    """The moderation queue: oldest change first."""
    query = (
        select(ParkingSpot)
        .order_by(ParkingSpot.updated_at, ParkingSpot.id)
        .limit(limit)
        .offset(offset)
    )
    if status is not None:
        query = query.where(ParkingSpot.verification_status == status)
    spots = list(session.execute(query).scalars())
    standings = host_service.get_standings(session, {spot.host_id for spot in spots})
    return ListingPage(
        items=[to_response(spot, standings.get(spot.host_id)) for spot in spots],
        limit=limit,
        offset=offset,
    )


def moderate(
    session: Session,
    admin: Principal,
    listing_id: uuid.UUID,
    action: ModerationAction,
    reason: str | None,
    meta: RequestMeta,
) -> ListingResponse:
    spot = session.get(ParkingSpot, listing_id, with_for_update=True)
    if spot is None:
        raise _not_found()
    standing = host_service.get_standing(session, spot.host_id)
    if standing is not None and standing.user_id == admin.user_id:
        raise AppError("FORBIDDEN", "You cannot moderate your own listing.", 403)
    allowed_from, target = _MODERATION[action]
    if spot.verification_status not in allowed_from:
        raise AppError(
            "INVALID_TRANSITION",
            f"A {spot.verification_status} listing cannot be moved by '{action}'.",
            409,
            {"verification_status": spot.verification_status, "action": action},
        )
    fields = {"verification_status", "moderation_reason", "is_active"}
    before = _snapshot(spot, fields)
    spot.verification_status = target
    spot.moderation_reason = None if action == "verify" else reason
    if action == "suspend":
        spot.is_active = False  # LIST-R3: no new bookings; the host switches it on again later
    session.flush()
    _record(
        session,
        spot,
        "listing.moderated",
        admin,
        Capability.ADMINISTER,
        meta,
        before,
        _snapshot(spot, fields),
    )
    outbox.publish(session, LISTING_MODERATED, _payload(spot, action=action))
    session.commit()
    log.info("listing.moderated", listing_id=str(spot.id), action=action)
    return to_response(spot, standing)


# ---------- for outbox handlers (HOST-R4) ----------


def deactivate_all_for_host(session: Session, host_id: uuid.UUID, reason: str) -> int:
    """Switch off every active listing of a host. Runs inside the caller's transaction (an
    outbox handler); idempotent. Returns how many listings were switched off."""
    spots = session.execute(
        select(ParkingSpot)
        .where(ParkingSpot.host_id == host_id, ParkingSpot.is_active.is_(True))
        .with_for_update()
    ).scalars()
    count = 0
    for spot in spots:
        spot.is_active = False
        _record(
            session,
            spot,
            "listing.deactivated",
            None,
            Capability.ADMINISTER,
            audit.SYSTEM,
            {"is_active": True},
            {"is_active": False, "reason": reason},
        )
        outbox.publish(session, LISTING_DEACTIVATED, _payload(spot, reason=reason))
        count += 1
    session.flush()
    if count:
        log.info("listing.host_listings_deactivated", host_id=str(host_id), count=count)
    return count
