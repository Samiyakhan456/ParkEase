"""`GET /api/v1/config/public` (spec 14.3): settings the browser needs before its first call.

Only values that are safe to publish. Penalty policy text and booking limits join it when the
modules that own them arrive (and `platform_config` with them).
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.core.config import Settings

router = APIRouter(tags=["configuration"])

CURRENCY = "INR"


class MapDefaults(BaseModel):
    center_latitude: float
    center_longitude: float
    zoom: int


class SearchLimits(BaseModel):
    default_radius_m: int
    max_radius_m: int
    max_bbox_degrees: float
    max_page_size: int


class PublicConfig(BaseModel):
    currency: str
    map: MapDefaults
    search: SearchLimits
    place_search_enabled: bool


# Upper bound for `limit` on list and search endpoints (spec 2.3).
MAX_PAGE_SIZE = 100


@router.get("/config/public", summary="Public client configuration")
def public_config(request: Request) -> PublicConfig:
    settings: Settings = request.app.state.settings
    return PublicConfig(
        currency=CURRENCY,
        map=MapDefaults(
            center_latitude=settings.map_center_lat,
            center_longitude=settings.map_center_lng,
            zoom=settings.map_zoom,
        ),
        search=SearchLimits(
            default_radius_m=settings.search_default_radius_m,
            max_radius_m=settings.search_max_radius_m,
            max_bbox_degrees=settings.search_max_bbox_degrees,
            max_page_size=MAX_PAGE_SIZE,
        ),
        place_search_enabled=settings.geocoder != "none",
    )
