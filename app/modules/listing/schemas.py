"""Listing request and response models. Write models reject unknown fields (spec 16.3).

Coordinates are accepted as any finite number; the range check (LIST-R1) happens in the
service so it can answer with the spec's INVALID_LOCATION code.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

ParkingType = Literal["OPEN", "COVERED", "UNDERGROUND"]
VehicleType = Literal["BIKE", "CAR", "SUV", "VAN"]
Feature = Literal["CCTV", "SECURITY", "EV_CHARGING", "LIGHTING", "GUARD", "COVERED", "GATED_ACCESS"]
ListingStatus = Literal["PENDING", "VERIFIED", "REJECTED", "SUSPENDED"]
BookingType = Literal["HOURLY", "DAILY", "MONTHLY"]

MAX_PRICE_PAISE = 10_000_000  # Rs 1,00,000 for one hour, day or month
MAX_CAPACITY = 500
MAX_ADDRESS_COMPONENTS = 20


def _unique[T](values: list[T]) -> list[T]:
    """Drop repeats, keeping the order given."""
    return list(dict.fromkeys(values))


def _small_mapping(value: dict[str, str] | None) -> dict[str, str] | None:
    if value is not None and len(value) > MAX_ADDRESS_COMPONENTS:
        raise ValueError(f"At most {MAX_ADDRESS_COMPONENTS} address components")
    return value


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
PlaceRef = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
AddressComponents = Annotated[
    dict[Annotated[str, StringConstraints(max_length=50)], Annotated[str, Field(max_length=200)]],
    AfterValidator(_small_mapping),
    Field(examples=[{"locality": "Bandra West", "city": "Mumbai", "postcode": "400050"}]),
]
Latitude = Annotated[float, Field(allow_inf_nan=False, examples=[19.0596])]
Longitude = Annotated[float, Field(allow_inf_nan=False, examples=[72.8295])]
Paise = Annotated[int, Field(gt=0, le=MAX_PRICE_PAISE, description="Integer paise")]
VehicleTypes = Annotated[
    list[VehicleType], Field(min_length=1, max_length=4), AfterValidator(_unique)
]
Features = Annotated[list[Feature], Field(max_length=7), AfterValidator(_unique)]
Capacity = Annotated[int, Field(ge=1, le=MAX_CAPACITY)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class _WriteModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateListingRequest(_WriteModel):
    """LIST-F1, F4..F8. New listings start inactive and waiting for moderation."""

    title: Title
    description: Description | None = None
    latitude: Latitude
    longitude: Longitude
    place_ref: PlaceRef | None = None
    formatted_address: Address | None = None
    address_components: AddressComponents | None = None
    price_hourly_paise: Paise | None = None
    price_daily_paise: Paise | None = None
    price_monthly_paise: Paise | None = None
    parking_type: ParkingType
    supported_vehicle_types: VehicleTypes
    features: Features = []
    capacity: Capacity

    @model_validator(mode="after")
    def _at_least_one_price(self) -> Self:
        if (
            self.price_hourly_paise is None
            and self.price_daily_paise is None
            and self.price_monthly_paise is None
        ):
            raise ValueError("Set at least one of the hourly, daily or monthly prices")
        return self


# Fields a PATCH may not set to null.
_REQUIRED_ON_UPDATE = (
    "title",
    "latitude",
    "longitude",
    "parking_type",
    "supported_vehicle_types",
    "features",
    "capacity",
)


class UpdateListingRequest(_WriteModel):
    """LIST-F2: send only the fields to change; null clears an optional field."""

    title: Title | None = None
    description: Description | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    place_ref: PlaceRef | None = None
    formatted_address: Address | None = None
    address_components: AddressComponents | None = None
    price_hourly_paise: Paise | None = None
    price_daily_paise: Paise | None = None
    price_monthly_paise: Paise | None = None
    parking_type: ParkingType | None = None
    supported_vehicle_types: VehicleTypes | None = None
    features: Features | None = None
    capacity: Capacity | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for name in _REQUIRED_ON_UPDATE:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if ("latitude" in self.model_fields_set) != ("longitude" in self.model_fields_set):
            raise ValueError("Send latitude and longitude together")
        return self


class ModerateListingRequest(_WriteModel):
    action: Literal["verify", "reject", "suspend"]
    reason: Reason | None = Field(default=None, description="Required to reject or suspend")

    @model_validator(mode="after")
    def _reason_when_refusing(self) -> Self:
        if self.action != "verify" and self.reason is None:
            raise ValueError("A reason is required to reject or suspend a listing")
        return self


class DeactivateListingRequest(_WriteModel):
    cancel_existing: bool = Field(
        default=False,
        description="Also cancel the listing's bookings that have not checked in, with a full "
        "refund (LIST-R4). By default they are honoured.",
    )


class ListingImageResponse(BaseModel):
    id: uuid.UUID
    url: str = Field(examples=["/media/listings/3f9c0d1e2a4b5c6d7e8f901a2b3c4d5e.jpg"])
    position: int


class ListingResponse(BaseModel):
    id: uuid.UUID
    host_id: uuid.UUID
    title: str
    description: str | None
    latitude: float
    longitude: float
    place_ref: str | None
    formatted_address: str | None
    address_components: dict[str, Any] | None
    price_hourly_paise: int | None
    price_daily_paise: int | None
    price_monthly_paise: int | None
    currency: str
    parking_type: ParkingType
    supported_vehicle_types: list[VehicleType]
    features: list[Feature]
    capacity: int
    is_active: bool = Field(description="Switched on by the host (LIST-F9)")
    verification_status: ListingStatus = Field(description="Admin moderation (LIST-R2)")
    moderation_reason: str | None
    is_live: bool = Field(
        description="Visible to drivers: active, approved, and the host in good standing"
    )
    rating_avg: float
    rating_count: int
    images: list[ListingImageResponse]
    created_at: datetime
    updated_at: datetime


class ListingPage(BaseModel):
    items: list[ListingResponse]
    limit: int
    offset: int


class ListingCard(BaseModel):
    """What a search result shows about a live listing (spec 15.4 result list)."""

    id: uuid.UUID
    title: str
    latitude: float
    longitude: float
    formatted_address: str | None
    parking_type: ParkingType
    supported_vehicle_types: list[VehicleType]
    features: list[Feature]
    capacity: int
    price_hourly_paise: int | None
    price_daily_paise: int | None
    price_monthly_paise: int | None
    currency: str
    rating_avg: float
    rating_count: int
    photo_url: str | None = Field(description="First photo, or null when there is none")
