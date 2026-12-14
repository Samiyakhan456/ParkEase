"""Search request and response models (spec 8.4).

Query parameters reject unknown names, so a misspelt or unsupported filter is refused
instead of being silently ignored. Coordinates are any finite number here; the range check
happens in the service so it answers with the spec's INVALID_LOCATION code. The availability
window (`start`, `end`, GEO-F10) is checked there too, with INVALID_TIME_RANGE.
"""

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.core.clock import UtcDatetime
from app.core.public_config import MAX_PAGE_SIZE
from app.modules.listing.schemas import (
    MAX_PRICE_PAISE,
    BookingType,
    Feature,
    ListingCard,
    ParkingType,
    VehicleType,
)

SortOrder = Literal["distance", "price"]
MAX_OFFSET = 10_000


def _unique[T](values: list[T]) -> list[T]:
    return list(dict.fromkeys(values))


Coordinate = Annotated[float, Field(allow_inf_nan=False)]
PricePaise = Annotated[int, Field(ge=0, le=MAX_PRICE_PAISE)]


class _SearchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parking_type: Annotated[list[ParkingType], AfterValidator(_unique)] = Field(
        default_factory=list, description="Repeat to allow several types"
    )
    features: Annotated[list[Feature], AfterValidator(_unique)] = Field(
        default_factory=list, description="Every listed feature must be present"
    )
    vehicle_type: VehicleType | None = None
    booking_type: BookingType | None = Field(
        None, description="Only listings offering it; prices compare against its rate"
    )
    min_price_paise: PricePaise | None = None
    max_price_paise: PricePaise | None = None
    start: UtcDatetime | None = Field(
        None, description="With `end`: only listings with a free space for the whole window"
    )
    end: UtcDatetime | None = None
    sort: SortOrder = "distance"
    limit: int = Field(20, ge=1, le=MAX_PAGE_SIZE)
    offset: int = Field(0, ge=0, le=MAX_OFFSET)

    @model_validator(mode="after")
    def _window_together(self) -> Self:
        if (self.start is None) != (self.end is None):
            raise ValueError("Send start and end together")
        return self

    @model_validator(mode="after")
    def _price_range(self) -> Self:
        if (
            self.min_price_paise is not None
            and self.max_price_paise is not None
            and self.min_price_paise > self.max_price_paise
        ):
            raise ValueError("min_price_paise must not be greater than max_price_paise")
        return self


class NearbyParams(_SearchParams):
    lat: Coordinate
    lng: Coordinate
    radius_m: int | None = Field(None, ge=1, description="Default 1,000 m; at most 20,000 m")


class BboxParams(_SearchParams):
    min_lng: Coordinate
    min_lat: Coordinate
    max_lng: Coordinate
    max_lat: Coordinate


class Origin(BaseModel):
    latitude: float
    longitude: float


class SearchItem(ListingCard):
    distance_m: int = Field(description="From the search origin, in metres")
    rate_paise: int | None = Field(description="The listing's rate for `booking_type`")


class SearchPage(BaseModel):
    items: list[SearchItem]
    limit: int
    offset: int
    total: int
    booking_type: BookingType = Field(description="Whose rate `rate_paise` is")
    origin: Origin = Field(description="The search centre (viewport centre for bbox)")
    radius_m: int | None = None


class PlaceParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: Annotated[str, Field(min_length=2, max_length=100)]
    lat: Coordinate | None = Field(None, description="Map centre, to prefer nearby places")
    lng: Coordinate | None = None


class PlaceResult(BaseModel):
    name: str
    label: str
    latitude: float
    longitude: float


class PlacePage(BaseModel):
    items: list[PlaceResult]


class AreaParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: Annotated[str, Field(min_length=2, max_length=100, description="What the person has typed")]


class AreaResult(PlaceResult):
    spaces: int = Field(description="Live listings in the area")


class AreaPage(BaseModel):
    items: list[AreaResult]


class HotZone(BaseModel):
    geohash: str = Field(description="Precision-6 geohash cell, about 1.2 km by 0.6 km")
    lat: float = Field(description="Centre of the cell")
    lng: float
    bbox: list[float] = Field(description="[min_lng, min_lat, max_lng, max_lat]")
    searches: int


class HotZoneList(BaseModel):
    window_seconds: int
    available: bool = Field(description="False while Redis is off or failing: no counts then")
    items: list[HotZone]
