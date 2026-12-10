"""Listing endpoints (spec 8.3). HTTP only: rate limits, uploads and status codes here; every
rule lives in service.py."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status

from app.core.auth import Capability, Principal
from app.core.body_limit import max_body
from app.core.deps import (
    AdminDep,
    MetaDep,
    OptionalPrincipalDep,
    PublicStorageDep,
    RateLimiterDep,
    SessionDep,
    require,
)
from app.core.rate_limit import Rule
from app.core.uploads import PHOTO_MAX_BYTES, clean_photo, read_limited
from app.modules.booking import service as booking_service
from app.modules.listing import service
from app.modules.listing.schemas import (
    CreateListingRequest,
    DeactivateListingRequest,
    ListingImageResponse,
    ListingPage,
    ListingResponse,
    ListingStatus,
    ModerateListingRequest,
    UpdateListingRequest,
)

router = APIRouter()

# Rate limit (spec 16.3; values in docs/DECISIONS.md D21).
PHOTO_UPLOAD_PER_USER = Rule("listing_photo_upload_user", 60, 3600)
_MULTIPART_ALLOWANCE = 64 * 1024

ListingsDep = Annotated[Principal, Depends(require(Capability.MANAGE_OWN_LISTINGS))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


@router.post(
    "/listings",
    response_model=ListingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a listing; it starts switched off and waiting for moderation (LIST-F1)",
)
def create_listing(
    data: CreateListingRequest, principal: ListingsDep, session: SessionDep, meta: MetaDep
) -> ListingResponse:
    return service.create_listing(session, principal, data, meta)


@router.patch(
    "/listings/{listing_id}",
    response_model=ListingResponse,
    summary="Update a listing; content edits go back to moderation (LIST-F2)",
)
def update_listing(
    listing_id: uuid.UUID,
    data: UpdateListingRequest,
    principal: ListingsDep,
    session: SessionDep,
    meta: MetaDep,
) -> ListingResponse:
    return service.update_listing(
        session,
        principal,
        listing_id,
        data,
        meta,
        highest_booked_slot=booking_service.highest_booked_slot,  # LIST-R6 (DECISIONS D33)
    )


@router.post(
    "/listings/{listing_id}/images",
    response_model=ListingImageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a photo: JPEG, PNG or WebP up to 5 MB, at most 8 (LIST-F3)",
    openapi_extra=max_body(PHOTO_MAX_BYTES + _MULTIPART_ALLOWANCE),
)
def add_image(
    listing_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="JPEG, PNG or WebP, at most 5 MB")],
    principal: ListingsDep,
    session: SessionDep,
    storage: PublicStorageDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
) -> ListingImageResponse:
    limiter.enforce(PHOTO_UPLOAD_PER_USER, str(principal.user_id))
    clean = clean_photo(read_limited(file.file, PHOTO_MAX_BYTES))
    return service.add_image(session, principal, listing_id, clean, storage, meta)


@router.delete(
    "/listings/{listing_id}/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a photo (LIST-F3)",
)
def delete_image(
    listing_id: uuid.UUID,
    image_id: uuid.UUID,
    principal: ListingsDep,
    session: SessionDep,
    storage: PublicStorageDep,
    meta: MetaDep,
) -> Response:
    service.delete_image(session, principal, listing_id, image_id, storage, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/listings/{listing_id}/activate",
    response_model=ListingResponse,
    summary="Switch a listing on; needs a verified host (LIST-F9, HOST-R1)",
)
def activate(
    listing_id: uuid.UUID, principal: ListingsDep, session: SessionDep, meta: MetaDep
) -> ListingResponse:
    return service.activate(session, principal, listing_id, meta)


@router.post(
    "/listings/{listing_id}/deactivate",
    response_model=ListingResponse,
    summary="Switch a listing off; bookings are honoured unless cancel_existing (LIST-F9, "
    "LIST-R3/R4)",
)
def deactivate(
    listing_id: uuid.UUID,
    principal: ListingsDep,
    session: SessionDep,
    meta: MetaDep,
    data: DeactivateListingRequest | None = None,
) -> ListingResponse:
    cancel_existing = data is not None and data.cancel_existing
    return service.deactivate(session, principal, listing_id, meta, cancel_existing=cancel_existing)


@router.get(
    "/listings/{listing_id}",
    response_model=ListingResponse,
    summary="A live listing; owners and admins also see listings that are not live",
)
def get_listing(
    listing_id: uuid.UUID, principal: OptionalPrincipalDep, session: SessionDep
) -> ListingResponse:
    return service.get_listing(session, principal, listing_id)


@router.get("/hosts/me/listings", response_model=ListingPage, summary="Your listings")
def list_my_listings(
    principal: ListingsDep, session: SessionDep, limit: Limit = 50, offset: Offset = 0
) -> ListingPage:
    return service.list_my_listings(session, principal, limit, offset)


@router.get(
    "/admin/listings",
    response_model=ListingPage,
    summary="Listing moderation queue, oldest change first (ADMIN-F3)",
)
def list_for_moderation(
    admin: AdminDep,
    session: SessionDep,
    status_filter: Annotated[ListingStatus | None, Query(alias="status")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> ListingPage:
    return service.list_for_moderation(session, status_filter, limit, offset)


@router.post(
    "/admin/listings/{listing_id}/moderate",
    response_model=ListingResponse,
    summary="verify, reject or suspend a listing (LIST-R2; audited)",
)
def moderate(
    listing_id: uuid.UUID,
    data: ModerateListingRequest,
    admin: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> ListingResponse:
    return service.moderate(session, admin, listing_id, data.action, data.reason, meta)
