"""Host endpoints (spec 8.2). HTTP only: rate limits, uploads and status codes here; every rule
lives in service.py."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.core.auth import Capability, Principal
from app.core.body_limit import max_body
from app.core.deps import (
    AdminDep,
    FieldCipherDep,
    MetaDep,
    PrivateStorageDep,
    RateLimiterDep,
    SessionDep,
    require,
)
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.rate_limit import Rule
from app.core.storage import FileStorage
from app.core.uploads import DOCUMENT_MAX_BYTES, check_document, read_limited
from app.modules.host import service
from app.modules.host.schemas import (
    AdminHostPage,
    AdminHostResponse,
    DocumentType,
    HostCommissionRequest,
    HostDocumentResponse,
    HostResponse,
    HostReviewRequest,
    HostStatus,
    HostSuspendRequest,
    VerificationDetailsRequest,
)

log = get_logger("app.host")
router = APIRouter()

# Rate limit (spec 16.3; values in docs/DECISIONS.md D21).
DOCUMENT_UPLOAD_PER_USER = Rule("host_document_upload_user", 30, 3600)
# Multipart framing around the file; the file itself is checked against DOCUMENT_MAX_BYTES.
_MULTIPART_ALLOWANCE = 64 * 1024

HostProfileDep = Annotated[Principal, Depends(require(Capability.MANAGE_OWN_HOST_PROFILE))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]


def _private_file(storage: FileStorage, stored: service.StoredFile) -> FileResponse:
    path = storage.path(stored.key)
    if not path.is_file():
        log.error("host.document_file_missing", key=stored.key)
        raise AppError("NOT_FOUND", "The file is no longer available.", 404)
    return FileResponse(
        path,
        media_type=stored.content_type,
        filename=stored.download_name,
        headers={"Cache-Control": "private, no-store"},
    )


# ---------- the caller's own host profile ----------


@router.post(
    "/hosts",
    response_model=HostResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Become a host (HOST-F1); returns the existing profile (200) if already a host",
)
def become_host(
    principal: HostProfileDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
    response: Response,
) -> HostResponse:
    host, created = service.become_host(session, principal, cipher, meta)
    if not created:
        response.status_code = status.HTTP_200_OK
    return host


@router.get("/hosts/me", response_model=HostResponse, summary="Your host profile")
def get_my_host(
    principal: HostProfileDep, session: SessionDep, cipher: FieldCipherDep
) -> HostResponse:
    return service.get_my_host(session, principal, cipher)


@router.put(
    "/hosts/me/verification",
    response_model=HostResponse,
    summary="Submit identity, bank and ownership details for verification (HOST-F2..F6, R3)",
)
def submit_verification(
    data: VerificationDetailsRequest,
    principal: HostProfileDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
) -> HostResponse:
    return service.submit_verification(session, principal, data, cipher, meta)


@router.post(
    "/hosts/me/documents",
    response_model=HostDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a verification document: JPEG, PNG or PDF up to 8 MB (HOST-F2, HOST-R2)",
    openapi_extra=max_body(DOCUMENT_MAX_BYTES + _MULTIPART_ALLOWANCE),
)
def upload_document(
    doc_type: Annotated[DocumentType, Form()],
    file: Annotated[UploadFile, File(description="JPEG, PNG or PDF, at most 8 MB")],
    principal: HostProfileDep,
    session: SessionDep,
    storage: PrivateStorageDep,
    limiter: RateLimiterDep,
    meta: MetaDep,
) -> HostDocumentResponse:
    limiter.enforce(DOCUMENT_UPLOAD_PER_USER, str(principal.user_id))
    clean = check_document(read_limited(file.file, DOCUMENT_MAX_BYTES))
    return service.add_document(session, principal, doc_type, clean, storage, meta)


@router.get(
    "/hosts/me/documents/{document_id}",
    response_class=FileResponse,
    summary="Download one of your verification documents (HOST-R2)",
)
def download_my_document(
    document_id: uuid.UUID,
    principal: HostProfileDep,
    session: SessionDep,
    storage: PrivateStorageDep,
) -> FileResponse:
    return _private_file(storage, service.open_my_document(session, principal, document_id))


# ---------- administration ----------


@router.get(
    "/admin/hosts",
    response_model=AdminHostPage,
    summary="Host verification queue, oldest change first (ADMIN-F2)",
)
def list_hosts(
    admin: AdminDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    status_filter: Annotated[HostStatus | None, Query(alias="status")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> AdminHostPage:
    return service.list_hosts(session, cipher, status_filter, limit, offset)


@router.get("/admin/hosts/{host_id}", response_model=AdminHostResponse, summary="One host")
def get_host(
    host_id: uuid.UUID, admin: AdminDep, session: SessionDep, cipher: FieldCipherDep
) -> AdminHostResponse:
    return service.get_host_for_admin(session, cipher, host_id)


@router.get(
    "/admin/hosts/{host_id}/documents/{document_id}",
    response_class=FileResponse,
    summary="Download a host's verification document (HOST-R2; audited)",
)
def download_host_document(
    host_id: uuid.UUID,
    document_id: uuid.UUID,
    admin: AdminDep,
    session: SessionDep,
    storage: PrivateStorageDep,
    meta: MetaDep,
) -> FileResponse:
    stored = service.open_document_for_admin(session, admin, host_id, document_id, meta)
    return _private_file(storage, stored)


@router.post(
    "/admin/hosts/{host_id}/verification",
    response_model=AdminHostResponse,
    summary="start_review, verify or reject a host (HOST-F6; audited)",
)
def review_host(
    host_id: uuid.UUID,
    data: HostReviewRequest,
    admin: AdminDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
) -> AdminHostResponse:
    return service.review_host(session, admin, host_id, data.action, data.reason, cipher, meta)


@router.post(
    "/admin/hosts/{host_id}/suspend",
    response_model=AdminHostResponse,
    summary="Suspend a host; their listings go offline (HOST-R4; audited)",
)
def suspend_host(
    host_id: uuid.UUID,
    data: HostSuspendRequest,
    admin: AdminDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
) -> AdminHostResponse:
    return service.suspend_host(session, admin, host_id, data.reason, cipher, meta)


@router.put(
    "/admin/hosts/{host_id}/commission",
    response_model=AdminHostResponse,
    summary="Set the host's own commission rate, or null for the platform default (EARN-R2)",
)
def set_commission(
    host_id: uuid.UUID,
    data: HostCommissionRequest,
    admin: AdminDep,
    session: SessionDep,
    cipher: FieldCipherDep,
    meta: MetaDep,
) -> AdminHostResponse:
    return service.set_commission(
        session, admin, host_id, data.commission_bps, data.reason, cipher, meta
    )
