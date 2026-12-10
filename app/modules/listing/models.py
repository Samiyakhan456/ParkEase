"""Listing tables (spec 7.2). Private to the Listing module."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography, Geometry
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    cast,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from app.core.db import Base

PARKING_TYPES = ("OPEN", "COVERED", "UNDERGROUND")
VEHICLE_TYPES = ("BIKE", "CAR", "SUV", "VAN")
FEATURES = ("CCTV", "SECURITY", "EV_CHARGING", "LIGHTING", "GUARD", "COVERED", "GATED_ACCESS")
LISTING_STATUSES = ("PENDING", "VERIFIED", "REJECTED", "SUSPENDED")
# Plain `geometry` (no type modifier), so `CAST(location AS geometry)` matches the spec's
# `location::geometry` index expression.
PLAIN_GEOMETRY = Geometry(geometry_type=None, spatial_index=False)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _subset(column: str, values: tuple[str, ...]) -> str:
    return f"{column} <@ ARRAY[{', '.join(repr(v) for v in values)}]::text[]"


def _positive_or_null(column: str) -> str:
    return f"({column} IS NULL OR {column} > 0)"


class ParkingSpotImage(Base):
    __tablename__ = "parking_spot_images"
    __table_args__ = (Index("parking_spot_images_spot_idx", "spot_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    spot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parking_spots.id", ondelete="CASCADE"))
    # Key in the public storage root (served at /media/<key>): a random name.
    storage_path: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(server_default="0", default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ParkingSpot(Base):
    __tablename__ = "parking_spots"
    __table_args__ = (
        CheckConstraint(
            "price_hourly_paise IS NOT NULL OR price_daily_paise IS NOT NULL "
            "OR price_monthly_paise IS NOT NULL",
            name="has_price",
        ),
        CheckConstraint(
            " AND ".join(
                _positive_or_null(column)
                for column in ("price_hourly_paise", "price_daily_paise", "price_monthly_paise")
            ),
            name="prices_positive",
        ),
        CheckConstraint("capacity >= 1", name="capacity"),
        CheckConstraint(_in("parking_type", PARKING_TYPES), name="parking_type"),
        CheckConstraint(_in("verification_status", LISTING_STATUSES), name="verification_status"),
        CheckConstraint(
            "cardinality(supported_vehicle_types) >= 1 AND "
            + _subset("supported_vehicle_types", VEHICLE_TYPES),
            name="vehicle_types",
        ),
        CheckConstraint(_subset("features", FEATURES), name="features"),
        Index("parking_spots_location_gix", "location", postgresql_using="gist"),  # radius
        Index("parking_spots_active_idx", "is_active", "verification_status"),
        Index("parking_spots_host_idx", "host_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    host_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hosts.id"))
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    # (longitude, latitude) on the WGS 84 spheroid; distances come back in metres.
    location: Mapped[Any] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False)
    )
    place_ref: Mapped[str | None] = mapped_column(Text)
    formatted_address: Mapped[str | None] = mapped_column(Text)
    address_components: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    price_hourly_paise: Mapped[int | None]
    price_daily_paise: Mapped[int | None]
    price_monthly_paise: Mapped[int | None]
    currency: Mapped[str] = mapped_column(Text, server_default="INR", default="INR")
    parking_type: Mapped[str] = mapped_column(Text)
    supported_vehicle_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    features: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]"), default=list
    )
    capacity: Mapped[int]
    is_active: Mapped[bool] = mapped_column(server_default="false", default=False)
    verification_status: Mapped[str] = mapped_column(
        Text, server_default="PENDING", default="PENDING"
    )
    # Why an admin last rejected or suspended the listing, shown to the host (D19).
    moderation_reason: Mapped[str | None] = mapped_column(Text)
    rating_avg: Mapped[Decimal] = mapped_column(
        Numeric(3, 2), server_default="0", default=Decimal("0")
    )
    rating_count: Mapped[int] = mapped_column(server_default="0", default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    latitude: Mapped[float] = column_property(func.ST_Y(cast(location, PLAIN_GEOMETRY)))
    longitude: Mapped[float] = column_property(func.ST_X(cast(location, PLAIN_GEOMETRY)))

    images: Mapped[list[ParkingSpotImage]] = relationship(
        order_by=ParkingSpotImage.position,
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


# Bounding-box search (spec 8.4) compares in planar coordinates, so it needs its own index.
Index(
    "parking_spots_location_geom_gix",
    cast(ParkingSpot.__table__.c.location, PLAIN_GEOMETRY),
    postgresql_using="gist",
)
