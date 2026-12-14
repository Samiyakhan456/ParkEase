"""Search endpoints (spec 8.4) and the admin hot-zone list (spec 13). HTTP only: rate limits
and parameter parsing; every rule lives in service.py."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, Query, Request

from app.core.deps import (
    AdminDep,
    MetaDep,
    OptionalPrincipalDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
)
from app.core.rate_limit import Rule
from app.modules.geo import service
from app.modules.geo.cache import GeoCache
from app.modules.geo.geocoding import Geocoder
from app.modules.geo.hot_zones import HotZones
from app.modules.geo.schemas import (
    AreaPage,
    AreaParams,
    BboxParams,
    HotZoneList,
    NearbyParams,
    PlacePage,
    PlaceParams,
    SearchPage,
)

router = APIRouter()

# Rate limits (spec 16.3; values in docs/DECISIONS.md D27/D28).
PLACE_SEARCH_PER_IP = Rule("place_search_ip", 30, 60)
AREA_SUGGEST_PER_IP = Rule("area_suggest_ip", 120, 60)


def _search_rule(requests_per_minute: int) -> Rule:
    return Rule("search_ip", requests_per_minute, 60)


def get_geo_cache(request: Request) -> GeoCache:
    return cast(GeoCache, request.app.state.geo_cache)


def get_geocoder(request: Request) -> Geocoder:
    return cast(Geocoder, request.app.state.geocoder)


GeoCacheDep = Annotated[GeoCache, Depends(get_geo_cache)]


def get_hot_zones(request: Request) -> HotZones:
    return cast(HotZones, request.app.state.hot_zones)


GeocoderDep = Annotated[Geocoder, Depends(get_geocoder)]
HotZonesDep = Annotated[HotZones, Depends(get_hot_zones)]
SearchSessionHeader = Annotated[
    str | None,
    Header(
        alias="X-Search-Session",
        description="The client's search session id (8-64 letters, digits, - or _)",
    ),
]


def _client(meta: MetaDep) -> str:
    return meta.ip or "unknown"


@router.get("/search/nearby", summary="Live listings within a radius of a point")
def search_nearby(
    params: Annotated[NearbyParams, Query()],
    session: SessionDep,
    settings: SettingsDep,
    cache: GeoCacheDep,
    zones: HotZonesDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    principal: OptionalPrincipalDep,
    search_session: SearchSessionHeader = None,
) -> SearchPage:
    limiter.enforce(_search_rule(settings.search_requests_per_minute), _client(meta))
    context = service.SearchContext(search_session, principal.user_id if principal else None, zones)
    return service.search_nearby(session, cache, settings, params, context)


@router.get("/search/bbox", summary="Live listings inside the map viewport")
def search_bbox(
    params: Annotated[BboxParams, Query()],
    session: SessionDep,
    settings: SettingsDep,
    zones: HotZonesDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
    principal: OptionalPrincipalDep,
    search_session: SearchSessionHeader = None,
) -> SearchPage:
    limiter.enforce(_search_rule(settings.search_requests_per_minute), _client(meta))
    context = service.SearchContext(search_session, principal.user_id if principal else None, zones)
    return service.search_bbox(session, settings, params, context)


@router.get("/search/places", summary="Find a place by name or pincode (for the map)")
def search_places(
    params: Annotated[PlaceParams, Query()],
    cache: GeoCacheDep,
    geocoder: GeocoderDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
) -> PlacePage:
    limiter.enforce(PLACE_SEARCH_PER_IP, _client(meta))
    return service.find_places(cache, geocoder, limiter, params)


@router.get(
    "/search/areas",
    summary="Areas with live parking matching typed text (the search page's suggestions)",
)
def suggest_areas(
    params: Annotated[AreaParams, Query()],
    session: SessionDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
) -> AreaPage:
    limiter.enforce(AREA_SUGGEST_PER_IP, _client(meta))
    return service.suggest_areas(session, params)


@router.get(
    "/admin/metrics/hotzones",
    response_model=HotZoneList,
    summary="The most searched areas of the last hour (spec 13 hot zones; from Redis)",
    description=(
        "Searches counted per precision-6 geohash cell over `HOT_ZONE_WINDOW_SECONDS`. "
        "`available: false` with no items while Redis is off or failing."
    ),
)
def hot_zones(
    _: AdminDep,
    zones: HotZonesDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> HotZoneList:
    return service.hot_zones(zones, limit)
