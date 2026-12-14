"""Geo service (spec 8.4): radius and viewport search, the nearby cache, place lookup and
`search_events`.

The Geo module owns no listing data: it asks the Listing module (which owns `parking_spots`)
for live listings and only adds caching, validation and analytics on top.
"""

import hashlib
import json
import math
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import analytics, clock
from app.core.after_commit import after_commit
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.metrics import CACHE_LOOKUPS
from app.core.rate_limit import RateLimiter, Rule
from app.modules.booking import service as booking_service
from app.modules.geo import geohash
from app.modules.geo.cache import GeoCache
from app.modules.geo.geocoding import Geocoder, GeocoderUnavailable
from app.modules.geo.hot_zones import HotZones
from app.modules.geo.models import SearchEvent
from app.modules.geo.schemas import (
    AreaPage,
    AreaParams,
    AreaResult,
    BboxParams,
    HotZone,
    HotZoneList,
    NearbyParams,
    Origin,
    PlacePage,
    PlaceParams,
    PlaceResult,
    SearchItem,
    SearchPage,
)
from app.modules.listing import service as listing_service
from app.modules.listing.service import Box, Circle, SpotFilters, SpotPage

log = get_logger("app.geo")

CACHE_PRECISION = 6  # the searcher's cell (about 1.2 km x 0.6 km)
VERSION_PRECISION = 5  # invalidation cells (about 4.9 km x 4.9 km)
MAX_CACHED_CANDIDATES = 2000  # larger areas are searched directly, without the cache
MAX_VERSION_CELLS = 400
STORED_ORIGIN_DECIMALS = 3  # search_events keep the origin to about 110 m (DECISIONS D27)
# Nominatim's usage policy: at most one request a second from the whole application.
PLACE_LOOKUP_UPSTREAM = Rule("place_lookup_upstream", 1, 1.0)
_METRES_PER_DEGREE_LATITUDE = 110_574.0  # the smallest value (at the equator): widest box
_METRES_PER_DEGREE_LONGITUDE_AT_EQUATOR = 111_320.0
START_LEEWAY = timedelta(seconds=60)  # as for bookings (BOOK-R3)
MAX_WINDOW = timedelta(days=400)


@dataclass(frozen=True)
class SearchContext:
    session_id: str | None  # X-Search-Session, as sent
    user_id: uuid.UUID | None
    hot_zones: HotZones | None = None  # counts the search's area (spec 13) once committed


# ---------- validation ----------


def _invalid_location() -> AppError:
    return AppError(
        "INVALID_LOCATION",
        "The location is not valid: latitude must be between -90 and 90, "
        "longitude between -180 and 180.",
        422,
    )


def _check_point(latitude: float, longitude: float) -> None:
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise _invalid_location()


def _invalid(message: str, **details: Any) -> AppError:
    return AppError("VALIDATION_ERROR", message, 422, details)


def _invalid_time(message: str) -> AppError:
    return AppError("INVALID_TIME_RANGE", message, 422)


def _window(params: NearbyParams | BboxParams) -> tuple[datetime, datetime] | None:
    """GEO-F10: the availability window, if the search has one."""
    if params.start is None or params.end is None:
        return None
    if params.end <= params.start:
        raise _invalid_time("The end must be later than the start.")
    if params.end - params.start > MAX_WINDOW:
        raise _invalid_time("Search a window of at most 400 days.")
    if params.start < clock.now() - START_LEEWAY:
        raise _invalid_time("The start is in the past. Choose a time from now on.")
    return params.start, params.end


def _available_among(
    session: Session,
    area: Circle | Box,
    filters: SpotFilters,
    among: list[uuid.UUID] | None,
    window: tuple[datetime, datetime] | None,
) -> list[uuid.UUID] | None:
    """Narrow the candidates to listings a booking for the window would get a space on (the
    Booking module applies the same rules as when it books, so the two agree)."""
    if window is None:
        return among
    capacities = listing_service.live_spot_capacities(
        session, area=area, filters=filters, among=among
    )
    return sorted(booking_service.available_spot_ids(session, capacities, *window))


def _filters(params: NearbyParams | BboxParams) -> SpotFilters:
    return SpotFilters(
        parking_types=frozenset(params.parking_type),
        vehicle_type=params.vehicle_type,
        features=frozenset(params.features),
        booking_type=params.booking_type,
        min_price_paise=params.min_price_paise,
        max_price_paise=params.max_price_paise,
    )


# ---------- the nearby cache (GEO-R1) ----------


def _candidate_plan(cell: str, radius_m: float) -> tuple[Circle, list[str]] | None:
    """The circle around the cell's centre that holds every listing any searcher in the cell
    could find within `radius_m`, and the invalidation cells that circle touches. None when
    the area is too large to be worth caching."""
    centre_lat, centre_lng = geohash.centre(cell)
    min_lat, min_lng, max_lat, max_lng = geohash.bounds(cell)
    corner_m = max(
        geohash.haversine_m(centre_lat, centre_lng, lat, lng)
        for lat in (min_lat, max_lat)
        for lng in (min_lng, max_lng)
    )
    # 1% and 10 m of slack cover the difference between the sphere and the spheroid.
    reach_m = (radius_m + corner_m) * 1.01 + 10
    dlat = reach_m / _METRES_PER_DEGREE_LATITUDE
    widest_lat = min(89.0, max(abs(centre_lat - dlat), abs(centre_lat + dlat)))
    dlng = reach_m / (_METRES_PER_DEGREE_LONGITUDE_AT_EQUATOR * math.cos(math.radians(widest_lat)))
    if centre_lng - dlng < -180 or centre_lng + dlng > 180:
        return None
    south, north = centre_lat - dlat, centre_lat + dlat
    west, east = centre_lng - dlng, centre_lng + dlng
    cells = geohash.covering(south, west, north, east, VERSION_PRECISION)
    if len(cells) > MAX_VERSION_CELLS:
        return None
    return Circle(centre_lat, centre_lng, reach_m), cells


def _filters_key(radius_m: int, filters: SpotFilters) -> str:
    """The filters that decide the candidate list (prices are checked at read time)."""
    document = {
        "r": radius_m,
        "t": sorted(filters.parking_types),
        "v": filters.vehicle_type,
        "f": sorted(filters.features),
        "b": filters.booking_type,
    }
    raw = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode(), usedforsecurity=False).hexdigest()[:16]


def _cached_candidates(
    session: Session, cache: GeoCache, circle: Circle, radius_m: int, filters: SpotFilters
) -> list[uuid.UUID] | None:
    """Candidate listing ids from the cache (filling it on a miss), or None to search the
    database directly."""
    cell = geohash.encode(circle.latitude, circle.longitude, CACHE_PRECISION)
    plan = _candidate_plan(cell, radius_m)
    if plan is None:
        CACHE_LOOKUPS.labels("nearby", "skipped").inc()
        return None
    reach, cells = plan
    key = f"nearby:{cell}:{_filters_key(radius_m, filters)}"
    lookup = cache.lookup_candidates(key, cells)
    if lookup is None:
        return None
    if lookup.ids is not None:
        return lookup.ids
    # The versions were read before this query, so a change committed meanwhile makes the
    # stored list stale at once instead of hiding the change.
    ids = listing_service.spot_ids_within(session, reach, filters, cap=MAX_CACHED_CANDIDATES)
    if ids is None or lookup.signature is None:
        CACHE_LOOKUPS.labels("nearby", "skipped").inc()
        return None
    cache.store_candidates(key, lookup.signature, ids)
    CACHE_LOOKUPS.labels("nearby", "miss").inc()
    return ids


def invalidate_listing(session: Session, cache: GeoCache, listing_id: uuid.UUID) -> bool:
    """Make every cached candidate list that may include the listing stale (outbox handler)."""
    location = listing_service.location_of(session, listing_id)
    if location is None:
        return False
    return cache.bump(geohash.encode(*location, VERSION_PRECISION))


# ---------- search ----------


def _session_id(raw: str | None) -> str | None:
    """Analytics must never break search: an unusable header is ignored."""
    return analytics.clean_session_id(raw)


def _record(
    session: Session,
    context: SearchContext,
    origin: tuple[float, float],
    radius_m: int | None,
    filters: dict[str, Any],
    results: int,
) -> None:
    """GEO-R2: one row per search (the first page only; later pages are the same search),
    and one more search for its area's hot-zone count once that row is committed."""
    session.add(
        SearchEvent(
            session_id=_session_id(context.session_id),
            user_id=context.user_id,
            lat=round(origin[0], STORED_ORIGIN_DECIMALS),
            lng=round(origin[1], STORED_ORIGIN_DECIMALS),
            radius_m=radius_m,
            filters=filters,
            results_count=results,
            created_at=clock.now(),
        )
    )
    if context.hot_zones is not None:
        after_commit(session, partial(context.hot_zones.count, origin[0], origin[1]))


def _filters_document(kind: str, params: NearbyParams | BboxParams) -> dict[str, Any]:
    values = params.model_dump(
        mode="json",
        include={
            "parking_type",
            "features",
            "vehicle_type",
            "booking_type",
            "min_price_paise",
            "max_price_paise",
            "start",
            "end",
            "sort",
        },
        exclude_none=True,
    )
    return {"kind": kind, **{key: value for key, value in values.items() if value != []}}


def _page(
    page: SpotPage,
    params: NearbyParams | BboxParams,
    filters: SpotFilters,
    origin: tuple[float, float],
    radius_m: int | None,
) -> SearchPage:
    rate_field = f"price_{filters.rate_type.lower()}_paise"
    return SearchPage(
        items=[
            SearchItem(
                **match.card.model_dump(),
                distance_m=round(match.distance_m),
                rate_paise=getattr(match.card, rate_field),
            )
            for match in page.matches
        ],
        limit=params.limit,
        offset=params.offset,
        total=page.total,
        booking_type=filters.rate_type,
        origin=Origin(latitude=origin[0], longitude=origin[1]),
        radius_m=radius_m,
    )


def search_nearby(
    session: Session,
    cache: GeoCache,
    settings: Settings,
    params: NearbyParams,
    context: SearchContext,
) -> SearchPage:
    """GEO-F1/F3: live listings within `radius_m` of a point, nearest first by default."""
    _check_point(params.lat, params.lng)
    radius_m = params.radius_m or settings.search_default_radius_m
    if radius_m > settings.search_max_radius_m:
        raise _invalid(
            f"radius_m must be at most {settings.search_max_radius_m} metres.",
            max_radius_m=settings.search_max_radius_m,
        )
    filters = _filters(params)
    window = _window(params)
    origin = (params.lat, params.lng)
    circle = Circle(params.lat, params.lng, radius_m)
    among = _cached_candidates(session, cache, circle, radius_m, filters)
    among = _available_among(session, circle, filters, among, window)
    page = listing_service.find_live_spots(
        session,
        origin=origin,
        area=circle,
        filters=filters,
        sort=params.sort,
        limit=params.limit,
        offset=params.offset,
        among=among,
    )
    if params.offset == 0:
        _record(session, context, origin, radius_m, _filters_document("nearby", params), page.total)
    session.commit()
    return _page(page, params, filters, origin, radius_m)


def search_bbox(
    session: Session, settings: Settings, params: BboxParams, context: SearchContext
) -> SearchPage:
    """GEO-F2/F4: live listings inside the map viewport, nearest to its centre first."""
    _check_point(params.min_lat, params.min_lng)
    _check_point(params.max_lat, params.max_lng)
    if params.min_lat >= params.max_lat or params.min_lng >= params.max_lng:
        raise _invalid(
            "The box needs min_lat < max_lat and min_lng < max_lng "
            "(boxes across the 180th meridian are not supported)."
        )
    limit = settings.search_max_bbox_degrees
    if params.max_lat - params.min_lat > limit or params.max_lng - params.min_lng > limit:
        raise _invalid(
            f"The area is too large: each side may span at most {limit} degrees. Zoom in.",
            max_bbox_degrees=limit,
        )
    filters = _filters(params)
    window = _window(params)
    origin = ((params.min_lat + params.max_lat) / 2, (params.min_lng + params.max_lng) / 2)
    box = Box(params.min_lat, params.min_lng, params.max_lat, params.max_lng)
    page = listing_service.find_live_spots(
        session,
        origin=origin,
        area=box,
        filters=filters,
        sort=params.sort,
        limit=params.limit,
        offset=params.offset,
        among=_available_among(session, box, filters, None, window),
    )
    if params.offset == 0:
        document = _filters_document("bbox", params)
        document["bbox"] = [params.min_lng, params.min_lat, params.max_lng, params.max_lat]
        _record(session, context, origin, None, document, page.total)
    session.commit()
    return _page(page, params, filters, origin, None)


# ---------- place lookup (DECISIONS D28) ----------


def find_places(
    cache: GeoCache, geocoder: Geocoder, limiter: RateLimiter, params: PlaceParams
) -> PlacePage:
    """Places matching typed text ("Bandra", "400050"), near the map centre first. The text
    is never logged: it can be someone's address."""
    query = " ".join(params.q.split())
    if len(query) < 2:
        raise _invalid("Type at least two characters.")
    near: tuple[float, float] | None = None
    if params.lat is not None and params.lng is not None:
        _check_point(params.lat, params.lng)
        near = (params.lat, params.lng)
    rounded = "-" if near is None else f"{near[0]:.1f},{near[1]:.1f}"
    key = hashlib.sha256(f"{query.casefold()}|{rounded}".encode()).hexdigest()
    cached = cache.get_places(key)
    if cached is not None:
        return PlacePage(items=[PlaceResult(**place) for place in cached])
    limiter.enforce(PLACE_LOOKUP_UPSTREAM, "nominatim")
    try:
        places = geocoder.search(query, near=near)
    except GeocoderUnavailable as exc:
        log.warning("geo.place_lookup_failed", reason=str(exc))
        raise AppError(
            "PROVIDER_UNAVAILABLE",
            "Place search is not available right now. Use your location or move the map.",
            503,
        ) from exc
    found = [place.as_dict() for place in places]
    cache.put_places(key, found)
    log.info("geo.places_looked_up", query_length=len(query), results=len(found))
    return PlacePage(items=[PlaceResult(**place) for place in found])


AREA_SUGGESTIONS = 6


def suggest_areas(session: Session, params: AreaParams) -> AreaPage:
    """The search page's "Where?" suggestions as the person types (DECISIONS D90): areas
    with live parking, from ParkEase's own listings, so no third-party geocoder is asked on
    every keystroke. The text is never logged."""
    query = " ".join(params.q.split())
    if len(query) < 2:
        raise _invalid("Type at least two characters.")
    items = []
    for match in listing_service.suggest_areas(session, query, limit=AREA_SUGGESTIONS):
        place = ", ".join(part for part in (match.area, match.city) if part)
        label = f"{place} {match.postcode}" if match.postcode else place
        items.append(
            AreaResult(
                name=match.area,
                label=label,
                latitude=match.latitude,
                longitude=match.longitude,
                spaces=match.spaces,
            )
        )
    return AreaPage(items=items)


# ---------- metrics (spec 20.3, for the admin summary) ----------


def count_searches(session: Session, start: datetime, end: datetime) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(SearchEvent)
            .where(SearchEvent.created_at >= start, SearchEvent.created_at < end)
        )
        or 0
    )


def first_searches(session: Session, session_ids: Collection[str]) -> dict[str, datetime]:
    """Each search session's first search (search-to-booking time)."""
    if not session_ids:
        return {}
    rows = session.execute(
        select(SearchEvent.session_id, func.min(SearchEvent.created_at))
        .where(SearchEvent.session_id.in_(list(session_ids)))
        .group_by(SearchEvent.session_id)
    ).all()
    return {str(row[0]): row[1] for row in rows}


# ---------- hot zones (spec 13, DECISIONS D76) ----------


def hot_zones(zones: HotZones, limit: int) -> HotZoneList:
    """GET /admin/metrics/hotzones: the most searched areas of the window (from Redis)."""
    busiest = zones.busiest(limit)
    items = []
    for zone in busiest or []:
        lat, lng = geohash.centre(zone.cell)
        min_lat, min_lng, max_lat, max_lng = geohash.bounds(zone.cell)
        items.append(
            HotZone(
                geohash=zone.cell,
                lat=round(lat, 6),
                lng=round(lng, 6),
                bbox=[round(v, 6) for v in (min_lng, min_lat, max_lng, max_lat)],
                searches=zone.searches,
            )
        )
    return HotZoneList(
        window_seconds=zones.window_seconds, available=busiest is not None, items=items
    )
