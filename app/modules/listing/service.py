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
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast

from geoalchemy2 import WKTElement
from sqlalchemy import Boolean, ColumnElement, and_, func, or_, select, update
from sqlalchemy import cast as sql_cast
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
from app.modules.listing.models import PLAIN_GEOMETRY, ParkingSpot, ParkingSpotImage
from app.modules.listing.schemas import (
    BookingType,
    CreateListingRequest,
    Feature,
    ListingCard,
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
# Reads the highest capacity slot held by a current or future booking of a listing (0: none).
# The Booking module provides it; the router passes it in, so the two services do not import
# each other (DECISIONS D33).
BookedSlotReader = Callable[[Session, uuid.UUID], int]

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
    *,
    highest_booked_slot: BookedSlotReader,
) -> ListingResponse:
    # The row lock also waits for bookings in flight (they hold it FOR SHARE, spec 10).
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    requested = data.model_dump(exclude_unset=True)
    before = _snapshot(spot)
    new_capacity = requested.get("capacity")
    if new_capacity is not None and new_capacity < spot.capacity:
        held = highest_booked_slot(session, spot.id)
        if new_capacity < held:  # LIST-R6
            raise AppError(
                "CAPACITY_CONFLICT",
                f"Space {held} is booked, so capacity cannot go below {held} until that "
                "booking ends or is cancelled.",
                409,
                {"highest_booked_slot": held},
            )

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
    # LIST-R5: bookings keep the prices snapshotted when they were made.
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
    session: Session,
    principal: Principal,
    listing_id: uuid.UUID,
    meta: RequestMeta,
    *,
    cancel_existing: bool = False,
) -> ListingResponse:
    """LIST-R3: an inactive listing takes no new bookings. LIST-R4: existing bookings are
    honoured, unless the host asks to cancel them (`cancel_existing`); the Booking module
    then cancels them from the outbox with a full refund. Asking again on a listing that is
    already off cancels the bookings that remain."""
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if not spot.is_active and not cancel_existing:
        return to_response(spot, standing)
    was_active = spot.is_active
    spot.is_active = False
    session.flush()
    _record(
        session,
        spot,
        "listing.deactivated",
        principal,
        Capability.MANAGE_OWN_LISTINGS,
        meta,
        {"is_active": was_active},
        {"is_active": False, "cancel_existing": cancel_existing},
    )
    outbox.publish(
        session,
        LISTING_DEACTIVATED,
        _payload(spot, reason="host", cancel_existing=cancel_existing),
    )
    session.commit()
    log.info("listing.deactivated", listing_id=str(spot.id), cancel_existing=cancel_existing)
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


# ---------- search (for the Geo module, spec 8.4) ----------

_RATE_COLUMNS = {
    "HOURLY": ParkingSpot.price_hourly_paise,
    "DAILY": ParkingSpot.price_daily_paise,
    "MONTHLY": ParkingSpot.price_monthly_paise,
}
SortOrder = Literal["distance", "price"]


@dataclass(frozen=True)
class SpotFilters:
    """Search filters (GEO-F6..F9). Prices compare against the rate for `booking_type`, or the
    hourly rate when no booking type is given (DECISIONS D26)."""

    parking_types: frozenset[str] = field(default_factory=frozenset)
    vehicle_type: str | None = None
    features: frozenset[str] = field(default_factory=frozenset)
    booking_type: BookingType | None = None  # when set, only listings that offer it
    min_price_paise: int | None = None
    max_price_paise: int | None = None

    @property
    def rate_type(self) -> BookingType:
        return self.booking_type or "HOURLY"


@dataclass(frozen=True)
class Circle:
    latitude: float
    longitude: float
    radius_m: float


@dataclass(frozen=True)
class Box:
    min_latitude: float
    min_longitude: float
    max_latitude: float
    max_longitude: float


@dataclass(frozen=True)
class SpotMatch:
    card: ListingCard
    distance_m: float


@dataclass(frozen=True)
class SpotPage:
    matches: list[SpotMatch]
    total: int


def _geography(latitude: float, longitude: float) -> ColumnElement[Any]:
    return func.ST_GeogFromText(
        f"SRID=4326;POINT({longitude:.{COORDINATE_DECIMALS}f} {latitude:.{COORDINATE_DECIMALS}f})"
    )


def _within(area: Circle | Box) -> ColumnElement[bool]:
    if isinstance(area, Circle):
        # Radius search on geography: metres, served by parking_spots_location_gix.
        return func.ST_DWithin(
            ParkingSpot.location, _geography(area.latitude, area.longitude), area.radius_m
        )
    # Viewport search in planar coordinates, served by parking_spots_location_geom_gix.
    envelope = func.ST_MakeEnvelope(
        area.min_longitude, area.min_latitude, area.max_longitude, area.max_latitude, 4326
    )
    overlaps = sql_cast(ParkingSpot.location, PLAIN_GEOMETRY).op("&&", return_type=Boolean)
    return cast(ColumnElement[bool], overlaps(envelope))


def _live_conditions(session: Session) -> list[ColumnElement[bool]]:
    """LIST-R2 in SQL: switched on, approved, and the host in good standing."""
    conditions = [ParkingSpot.is_active.is_(True), ParkingSpot.verification_status == "VERIFIED"]
    hidden = host_service.host_ids_hiding_listings(session)
    if hidden:
        conditions.append(ParkingSpot.host_id.not_in(hidden))
    return conditions


def _filter_conditions(filters: SpotFilters, *, prices: bool) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if filters.parking_types:
        conditions.append(ParkingSpot.parking_type.in_(sorted(filters.parking_types)))
    if filters.vehicle_type is not None:
        conditions.append(ParkingSpot.supported_vehicle_types.contains([filters.vehicle_type]))
    if filters.features:
        conditions.append(ParkingSpot.features.contains(sorted(filters.features)))
    rate = _RATE_COLUMNS[filters.rate_type]
    if filters.booking_type is not None:
        conditions.append(rate.is_not(None))
    if prices and filters.min_price_paise is not None:
        conditions.append(rate >= filters.min_price_paise)
    if prices and filters.max_price_paise is not None:
        conditions.append(rate <= filters.max_price_paise)
    return conditions


def _card(spot: ParkingSpot) -> ListingCard:
    return ListingCard(
        id=spot.id,
        title=spot.title,
        latitude=round(spot.latitude, COORDINATE_DECIMALS),
        longitude=round(spot.longitude, COORDINATE_DECIMALS),
        formatted_address=spot.formatted_address,
        parking_type=cast(ParkingType, spot.parking_type),
        supported_vehicle_types=cast(list[VehicleType], spot.supported_vehicle_types),
        features=cast(list[Feature], spot.features),
        capacity=spot.capacity,
        price_hourly_paise=spot.price_hourly_paise,
        price_daily_paise=spot.price_daily_paise,
        price_monthly_paise=spot.price_monthly_paise,
        currency=spot.currency,
        rating_avg=float(spot.rating_avg),
        rating_count=spot.rating_count,
        photo_url=_image_response(spot.images[0]).url if spot.images else None,
    )


def find_live_spots(
    session: Session,
    *,
    origin: tuple[float, float],
    area: Circle | Box,
    filters: SpotFilters,
    sort: SortOrder,
    limit: int,
    offset: int,
    among: Collection[uuid.UUID] | None = None,
) -> SpotPage:
    """Live listings in `area` that match `filters`, with their distance in metres from
    `origin` (latitude, longitude), sorted by distance or by the rate (cheapest first, then
    nearest). `among` narrows the search to candidate ids from the search cache; every rule is
    still checked here, so a stale candidate list can never show a hidden listing or an old
    price (GEO-R1)."""
    if among is not None and not among:
        return SpotPage(matches=[], total=0)
    distance = func.ST_Distance(ParkingSpot.location, _geography(*origin)).label("distance_m")
    conditions = [
        *_live_conditions(session),
        *_filter_conditions(filters, prices=True),
        _within(area),
    ]
    if among is not None:
        conditions.append(ParkingSpot.id.in_(list(among)))
    if sort == "distance":
        order = [distance, ParkingSpot.id]
    else:
        rate = _RATE_COLUMNS[filters.rate_type]
        order = [rate.asc().nulls_last(), distance, ParkingSpot.id]
    rows = session.execute(
        select(ParkingSpot, distance, func.count().over().label("total"))
        .where(*conditions)
        .order_by(*order)
        .limit(limit)
        .offset(offset)
    ).all()
    if rows:
        total = int(rows[0].total)
    elif offset == 0:
        total = 0
    else:  # past the last page: count without fetching
        total = session.scalar(select(func.count(ParkingSpot.id)).where(*conditions)) or 0
    return SpotPage(
        matches=[SpotMatch(card=_card(row[0]), distance_m=float(row[1])) for row in rows],
        total=total,
    )


def spot_ids_within(
    session: Session, circle: Circle, filters: SpotFilters, *, cap: int
) -> list[uuid.UUID] | None:
    """Candidate ids for the nearby-search cache: listings in `circle` that match the filters
    which rarely change (type, vehicles, features, offered booking type), whatever their
    status. Live status and prices are checked when results are built, so switching a listing
    on or off or changing its price never makes a cached list wrong. None when there are more
    than `cap` (not worth caching)."""
    ids = (
        session.execute(
            select(ParkingSpot.id)
            .where(*_filter_conditions(filters, prices=False), _within(circle))
            .limit(cap + 1)
        )
        .scalars()
        .all()
    )
    return None if len(ids) > cap else list(ids)


@dataclass(frozen=True)
class AreaMatch:
    """An area with live listings, for the search page's "Where?" suggestions."""

    area: str
    city: str | None
    postcode: str | None  # only when the text was a pincode
    latitude: float  # the average position of its live listings
    longitude: float
    spaces: int  # live listings in the area


def _like_prefix(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def suggest_areas(session: Session, text: str, *, limit: int) -> list[AreaMatch]:
    """Areas with live listings (LIST-R2) whose name starts with `text`, has a word starting
    with it, or whose city starts with it; for digits, whose pincode starts with them. Areas
    come from a listing's `address_components` ("area", or "locality" as hosts' clients send
    it); listings without one are found by place lookup instead. Name matches first, then
    the areas with the most spaces (DECISIONS D90)."""
    components = ParkingSpot.address_components
    # One row per live listing; grouped below on these named columns.
    live = (
        select(
            func.coalesce(components["area"].astext, components["locality"].astext).label("area"),
            components["city"].astext.label("city"),
            components["postcode"].astext.label("postcode"),
            func.ST_Y(sql_cast(ParkingSpot.location, PLAIN_GEOMETRY)).label("latitude"),
            func.ST_X(sql_cast(ParkingSpot.location, PLAIN_GEOMETRY)).label("longitude"),
        )
        .where(*_live_conditions(session))
        .subquery()
    )
    area, city = live.c.area, live.c.city
    pattern = _like_prefix(text)
    starts = area.ilike(pattern, escape="\\")
    if text.isdigit():
        groups: tuple[ColumnElement[Any], ...] = (area, city, live.c.postcode)
        match: ColumnElement[bool] = live.c.postcode.like(pattern)
    else:
        groups = (area, city)
        match = or_(
            starts, area.ilike(f"% {pattern}", escape="\\"), city.ilike(pattern, escape="\\")
        )
    spaces = func.count().label("spaces")
    rows = session.execute(
        select(*groups, spaces, func.avg(live.c.latitude), func.avg(live.c.longitude))
        .where(area.is_not(None), match)
        .group_by(*groups)
        .order_by(starts.desc(), spaces.desc(), area)
        .limit(limit)
    ).all()
    return [
        AreaMatch(
            area=row[0],
            city=row[1],
            postcode=row[2] if len(groups) == 3 else None,
            latitude=round(float(row[-2]), 5),
            longitude=round(float(row[-1]), 5),
            spaces=int(row[len(groups)]),
        )
        for row in rows
    ]


def location_of(session: Session, listing_id: uuid.UUID) -> tuple[float, float] | None:
    """(latitude, longitude) of a listing, or None if it does not exist."""
    row = session.execute(
        select(ParkingSpot.latitude, ParkingSpot.longitude).where(ParkingSpot.id == listing_id)
    ).first()
    return None if row is None else (float(row[0]), float(row[1]))


# ---------- for the Booking and Availability modules (spec 8.5, 8.6, 10) ----------


@dataclass(frozen=True)
class BookableSpot:
    """What booking needs to know about a listing: rates, vehicles, capacity and whether it
    takes bookings now (LIST-R2/R3)."""

    id: uuid.UUID
    host_id: uuid.UUID
    host_user_id: uuid.UUID | None
    title: str
    capacity: int
    currency: str
    rates: dict[str, int]  # offered booking types only: HOURLY/DAILY/MONTHLY -> paise
    vehicle_types: frozenset[str]
    live: bool
    commission_bps: int | None  # the host's own rate; None: the platform default


def _bookable(spot: ParkingSpot, standing: HostStanding | None) -> BookableSpot:
    rates = {
        booking_type: rate
        for booking_type, rate in (
            ("HOURLY", spot.price_hourly_paise),
            ("DAILY", spot.price_daily_paise),
            ("MONTHLY", spot.price_monthly_paise),
        )
        if rate is not None
    }
    return BookableSpot(
        id=spot.id,
        host_id=spot.host_id,
        host_user_id=None if standing is None else standing.user_id,
        title=spot.title,
        capacity=spot.capacity,
        currency=spot.currency,
        rates=rates,
        vehicle_types=frozenset(spot.supported_vehicle_types),
        live=_is_live(spot, standing),
        commission_bps=None if standing is None else standing.commission_bps,
    )


def lock_for_booking(session: Session, listing_id: uuid.UUID) -> BookableSpot | None:
    """Spec 10 step 2: read the listing under `FOR SHARE`. Bookings run side by side, while
    a capacity change, deactivation or availability change (which take the row FOR UPDATE)
    waits for them, and they wait for it."""
    spot = session.execute(
        select(ParkingSpot).where(ParkingSpot.id == listing_id).with_for_update(read=True)
    ).scalar_one_or_none()
    if spot is None:
        return None
    return _bookable(spot, host_service.get_standing(session, spot.host_id))


def bookable_spot(
    session: Session, listing_id: uuid.UUID, principal: Principal | None = None
) -> BookableSpot:
    """A listing for quotes and availability reads: live listings for everyone, and also
    listings that are not live for their owner and admins (404 otherwise)."""
    spot = session.get(ParkingSpot, listing_id)
    if spot is None:
        raise _not_found()
    standing = host_service.get_standing(session, spot.host_id)
    bookable = _bookable(spot, standing)
    if bookable.live:
        return bookable
    if principal is not None and (
        principal.can(Capability.ADMINISTER)
        or (standing is not None and standing.user_id == principal.user_id)
    ):
        return bookable
    raise _not_found()


def lock_own_listing(session: Session, principal: Principal, listing_id: uuid.UUID) -> BookableSpot:
    """The caller's own listing, locked FOR UPDATE for an availability change (AVAIL-F1..F3):
    it waits for bookings in flight, so its conflict check sees them (AVAIL-R5)."""
    spot, standing = _own_listing(session, principal, listing_id, lock=True)
    if standing.verification_status == "SUSPENDED":
        raise _host_suspended()
    return _bookable(spot, standing)


def own_listing(session: Session, principal: Principal, listing_id: uuid.UUID) -> BookableSpot:
    """The caller's own listing (404 for anyone else's), without a lock."""
    spot, standing = _own_listing(session, principal, listing_id)
    return _bookable(spot, standing)


def listing_cards(
    session: Session, listing_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, ListingCard]:
    """Card data (title, address, place, photo) for bookings, whatever the listings' status."""
    if not listing_ids:
        return {}
    spots = session.execute(select(ParkingSpot).where(ParkingSpot.id.in_(list(listing_ids))))
    return {spot.id: _card(spot) for spot in spots.scalars()}


def host_id_of(session: Session, listing_id: uuid.UUID) -> uuid.UUID | None:
    """Whose listing it is (for the ledger's host accounts), whatever its status."""
    return session.scalar(select(ParkingSpot.host_id).where(ParkingSpot.id == listing_id))


def listing_ids_of_host(session: Session, host_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        session.execute(select(ParkingSpot.id).where(ParkingSpot.host_id == host_id)).scalars()
    )


def host_ids_with_listings(session: Session) -> list[uuid.UUID]:
    """Hosts with at least one listing, whatever its status (the weekly digest)."""
    return list(
        session.execute(
            select(ParkingSpot.host_id).distinct().order_by(ParkingSpot.host_id)
        ).scalars()
    )


@dataclass(frozen=True)
class SimilarListing:
    listing_id: uuid.UUID
    host_id: uuid.UUID
    why: str  # "location" or "title"


def similar_listings_of_other_hosts(
    session: Session, listing_id: uuid.UUID, within_m: float
) -> list[SimilarListing]:
    """Older listings of other hosts at (nearly) the same spot or with the same title (case
    and spacing ignored): the Risk module's listing abuse rule (spec 8.14). Only older ones,
    so the host who was copied is not the one flagged."""
    spot = session.get(ParkingSpot, listing_id)
    if spot is None:
        return []
    same_title = func.lower(func.regexp_replace(func.trim(ParkingSpot.title), r"\s+", " ", "g"))
    wanted = " ".join(spot.title.split()).lower()
    near = func.ST_DWithin(ParkingSpot.location, spot.location, within_m)
    rows = session.execute(
        select(ParkingSpot.id, ParkingSpot.host_id, near, same_title == wanted)
        .where(
            ParkingSpot.host_id != spot.host_id,
            ParkingSpot.created_at < spot.created_at,
            or_(near, same_title == wanted),
        )
        .order_by(ParkingSpot.created_at, ParkingSpot.id)
        .limit(20)
    ).all()
    return [SimilarListing(row[0], row[1], "location" if row[2] else "title") for row in rows]


def count_rejected(session: Session, host_id: uuid.UUID) -> int:
    """The host's listings that are rejected now (spec 8.14)."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(ParkingSpot)
            .where(ParkingSpot.host_id == host_id, ParkingSpot.verification_status == "REJECTED")
        )
        or 0
    )


# ---------- ratings (REV-R4; written by the Review module) ----------


def lock_for_rating(session: Session, listing_id: uuid.UUID) -> bool:
    """Lock the listing's row so concurrent reviews recompute its rating one after another.
    False if there is no such listing."""
    locked = session.scalar(
        select(ParkingSpot.id).where(ParkingSpot.id == listing_id).with_for_update()
    )
    return locked is not None


def set_rating(session: Session, listing_id: uuid.UUID, average: Decimal, count: int) -> None:
    """Store a listing's rating aggregates, in the caller's transaction (REV-R4). A rating is not
    an edit by the host: `updated_at` is left alone."""
    session.execute(
        update(ParkingSpot)
        .where(ParkingSpot.id == listing_id)
        .values(rating_avg=average, rating_count=count, updated_at=ParkingSpot.updated_at)
    )


def live_spot_capacities(
    session: Session,
    *,
    area: Circle | Box,
    filters: SpotFilters,
    among: Collection[uuid.UUID] | None = None,
) -> dict[uuid.UUID, int]:
    """Capacity of every live listing in `area` that matches `filters` (prices included): the
    candidates of a search with an availability window (GEO-F10)."""
    if among is not None and not among:
        return {}
    conditions = [
        *_live_conditions(session),
        *_filter_conditions(filters, prices=True),
        _within(area),
    ]
    if among is not None:
        conditions.append(ParkingSpot.id.in_(list(among)))
    rows = session.execute(select(ParkingSpot.id, ParkingSpot.capacity).where(*conditions))
    return {row[0]: int(row[1]) for row in rows}


# ---------- metrics (spec 20.3, for the admin summary) ----------


@dataclass(frozen=True)
class SupplyCounts:
    live: int  # listings searchable now (LIST-R2)
    live_capacity: int  # their spaces in total
    created: int  # listings created in the period
    created_live: int  # of those, live now


def supply_counts(session: Session, start: datetime, end: datetime) -> SupplyCounts:
    live = and_(*_live_conditions(session))
    in_period = and_(ParkingSpot.created_at >= start, ParkingSpot.created_at < end)
    row = session.execute(
        select(
            func.count().filter(live),
            func.coalesce(func.sum(ParkingSpot.capacity).filter(live), 0),
            func.count().filter(in_period),
            func.count().filter(in_period & live),
        )
    ).one()
    return SupplyCounts(int(row[0]), int(row[1]), int(row[2]), int(row[3]))
