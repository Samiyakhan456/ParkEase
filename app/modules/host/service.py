"""Host service (spec 8.2): the only code that changes `hosts` and `host_documents`.

Verification states (HOST-F6, DECISIONS D18):

    NOT_SUBMITTED --submit--> PENDING --start_review--> UNDER_REVIEW --verify--> VERIFIED
                                 ^                            |
                                 +---------- resubmit --------+--reject--> REJECTED
    VERIFIED --sensitive change (HOST-R3)--> PENDING          (listings stay live)
    any --suspend (admin)--> SUSPENDED --start_review--> UNDER_REVIEW

Each public function is one business operation and one transaction (audit row and outbox
event included). Plain identity and bank numbers exist only inside this module: they are
encrypted at rest, masked in responses and never logged.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core import audit, clock, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal, Role
from app.core.crypto import FieldCipher, mask
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.storage import FileStorage, random_key
from app.core.uploads import CleanFile
from app.modules.host.models import Host, HostDocument
from app.modules.host.schemas import (
    AdminHostPage,
    AdminHostResponse,
    BankAccountView,
    DocumentType,
    HostContact,
    HostDocumentResponse,
    HostResponse,
    HostStatus,
    Requirement,
    VerificationDetailsRequest,
)
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import UserResponse

log = get_logger("app.host")

MAX_DOCUMENTS = 20

# Outbox topics published by this module. Payloads hold ids only.
HOST_CREATED = "host.created"
HOST_VERIFICATION_SUBMITTED = "host.verification_submitted"
HOST_REVERIFICATION_REQUESTED = "host.reverification_requested"
HOST_REVIEW_STARTED = "host.review_started"
HOST_VERIFIED = "host.verified"
HOST_REJECTED = "host.rejected"
HOST_SUSPENDED = "host.suspended"
HOST_COMMISSION_SET = "host.commission_set"

ReviewAction = Literal["start_review", "verify", "reject"]

# Statuses in which details may be (re)submitted, and in which an unchanged resubmission is a
# no-op because the profile is already waiting for, or has passed, review.
_SUBMITTABLE = {"NOT_SUBMITTED", "PENDING", "UNDER_REVIEW", "REJECTED", "VERIFIED"}
_ALREADY_SUBMITTED = {"PENDING", "UNDER_REVIEW", "VERIFIED"}


@dataclass(frozen=True)
class HostStanding:
    """What other modules (Listing, later Booking and Access) may know about a host."""

    host_id: uuid.UUID
    user_id: uuid.UUID
    verification_status: str
    previously_verified: bool
    commission_bps: int | None = None  # None: the platform default (spec 2.3)

    @property
    def can_publish(self) -> bool:
        """HOST-R1 / LIST-R2: only verified hosts activate listings."""
        return self.verification_status == "VERIFIED"

    @property
    def listings_may_stay_live(self) -> bool:
        """HOST-R3: during re-verification of a host who was verified, existing listings stay
        live. Rejection or suspension takes them down (the Listing module deactivates them)."""
        return self.can_publish or (
            self.previously_verified and self.verification_status in {"PENDING", "UNDER_REVIEW"}
        )


@dataclass(frozen=True)
class StoredFile:
    """A private file the HTTP layer may stream to an authorised caller."""

    key: str
    content_type: str
    download_name: str


# ---------- errors ----------


def _not_a_host() -> AppError:
    return AppError("NOT_FOUND", "You have not registered as a host yet.", 404)


def _host_not_found() -> AppError:
    return AppError("NOT_FOUND", "Host not found.", 404)


def _document_not_found() -> AppError:
    return AppError("NOT_FOUND", "Document not found.", 404)


def _suspended() -> AppError:
    return AppError(
        "INVALID_TRANSITION", "Your host profile is suspended. Please contact support.", 409
    )


def _invalid_transition(status: str, action: str) -> AppError:
    return AppError(
        "INVALID_TRANSITION",
        f"A host in status {status} cannot be moved by '{action}'.",
        409,
        {"verification_status": status, "action": action},
    )


def _incomplete(missing: list[Requirement]) -> AppError:
    return AppError(
        "VERIFICATION_INCOMPLETE",
        "Some details are still needed before verification.",
        409,
        {"missing": missing},
    )


# ---------- helpers ----------


def _host_for_user(session: Session, user_id: uuid.UUID, *, lock: bool = False) -> Host | None:
    query = select(Host).where(Host.user_id == user_id)
    if lock:
        query = query.with_for_update()
    return session.execute(query).scalar_one_or_none()


def _own_host(session: Session, user_id: uuid.UUID, *, lock: bool = False) -> Host:
    host = _host_for_user(session, user_id, lock=lock)
    if host is None:
        raise _not_a_host()
    return host


def _get_host(session: Session, host_id: uuid.UUID, *, lock: bool = False) -> Host:
    host = session.get(Host, host_id, with_for_update=lock)
    if host is None:
        raise _host_not_found()
    return host


def _bank_plain(data: VerificationDetailsRequest) -> str:
    """Canonical JSON, so an unchanged account compares equal."""
    return json.dumps(data.bank_account.model_dump(), sort_keys=True, separators=(",", ":"))


def _bank_view(cipher: FieldCipher, host: Host) -> BankAccountView | None:
    if host.bank_account_reference_enc is None:
        return None
    bank = json.loads(cipher.decrypt(host.bank_account_reference_enc))
    return BankAccountView(
        account_holder_name=bank["account_holder_name"],
        account_number_masked=mask(bank["account_number"]),
        ifsc=bank["ifsc"],
    )


def _has_verified_contact(contact: UserResponse) -> bool:
    return contact.phone_verified_at is not None or contact.email_verified_at is not None


def _has_identity_document(host: Host) -> bool:
    return any(document.doc_type == "IDENTITY" for document in host.documents)


def _missing(host: Host, contact: UserResponse | None) -> list[Requirement]:
    """Requirements for submission (and for an admin to verify), from what is stored."""
    missing: list[Requirement] = []
    if contact is None or not _has_verified_contact(contact):
        missing.append("contact_verification")
    if not _has_identity_document(host):
        missing.append("identity_document")
    if host.identity_number_enc is None:
        missing.append("identity_number")
    if host.bank_account_reference_enc is None:
        missing.append("bank_account")
    if not host.ownership_declaration or not host.ownership_declaration_text:
        missing.append("ownership_declaration")
    return missing


def _document_response(document: HostDocument) -> HostDocumentResponse:
    return HostDocumentResponse(
        id=document.id,
        doc_type=cast(DocumentType, document.doc_type),  # CHECK constraint guarantees it
        content_type=document.content_type,
        size_bytes=document.size_bytes,
        uploaded_at=document.uploaded_at,
    )


def _status(host: Host) -> HostStatus:
    return cast(HostStatus, host.verification_status)  # CHECK constraint guarantees it


def _fields(host: Host, cipher: FieldCipher, contact: UserResponse | None) -> dict[str, Any]:
    identity_number = (
        mask(cipher.decrypt(host.identity_number_enc)) if host.identity_number_enc else None
    )
    return {
        "id": host.id,
        "user_id": host.user_id,
        "verification_status": _status(host),
        "can_publish_listings": host.verification_status == "VERIFIED",
        "missing_for_submission": _missing(host, contact),
        "identity_number_masked": identity_number,
        "bank_account": _bank_view(cipher, host),
        "ownership_declaration": host.ownership_declaration,
        "ownership_declaration_text": host.ownership_declaration_text,
        "rejection_reason": host.rejection_reason,
        "verified_at": host.verified_at,
        "documents": [_document_response(document) for document in host.documents],
        "created_at": host.created_at,
        "updated_at": host.updated_at,
    }


def _response(host: Host, cipher: FieldCipher, contact: UserResponse | None) -> HostResponse:
    return HostResponse(**_fields(host, cipher, contact))


def _admin_response(
    host: Host, cipher: FieldCipher, contact: UserResponse | None
) -> AdminHostResponse:
    return AdminHostResponse(
        **_fields(host, cipher, contact),
        contact=None
        if contact is None
        else HostContact(
            name=contact.name,
            email=contact.email,
            phone=contact.phone,
            phone_verified_at=contact.phone_verified_at,
            email_verified_at=contact.email_verified_at,
        ),
        commission_bps=host.commission_bps,
    )


def _contact(session: Session, user_id: uuid.UUID) -> UserResponse | None:
    return identity_service.get_users(session, [user_id]).get(user_id)


def _snapshot(host: Host) -> dict[str, Any]:
    """For audit rows: statuses and reasons only, never the encrypted values."""
    return {
        "verification_status": host.verification_status,
        "rejection_reason": host.rejection_reason,
    }


def _payload(host: Host, **extra: str) -> dict[str, Any]:
    return {"host_id": str(host.id), "user_id": str(host.user_id), **extra}


def _clear_verification(host: Host) -> None:
    host.verified_at = None
    host.verified_by = None


# ---------- HOST-F1 registration ----------


def become_host(
    session: Session, principal: Principal, cipher: FieldCipher, meta: RequestMeta
) -> tuple[HostResponse, bool]:
    """Create the caller's host record and grant HOST. Calling it again returns the existing
    record. Returns (host, created)."""
    existing = _host_for_user(session, principal.user_id)
    if existing is not None:
        return _response(existing, cipher, _contact(session, principal.user_id)), False

    # grant_role locks the user row, so parallel calls for one user queue here; the one that
    # waited then finds the profile the other created.
    identity_service.grant_role(session, principal.user_id, Role.HOST)
    existing = _host_for_user(session, principal.user_id)
    if existing is not None:
        session.rollback()
        return _response(existing, cipher, _contact(session, principal.user_id)), False
    host = Host(id=uuid.uuid4(), user_id=principal.user_id)
    session.add(host)
    session.flush()
    audit.record(
        session,
        action="host.created",
        entity_type="host",
        entity_id=host.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.MANAGE_OWN_HOST_PROFILE),
        meta=meta,
        after={"verification_status": "NOT_SUBMITTED", "role_granted": Role.HOST.value},
    )
    outbox.publish(session, HOST_CREATED, _payload(host))
    session.commit()
    log.info("host.created", host_id=str(host.id), user_id=str(principal.user_id))
    return _response(host, cipher, _contact(session, principal.user_id)), True


def get_my_host(session: Session, principal: Principal, cipher: FieldCipher) -> HostResponse:
    host = _own_host(session, principal.user_id)
    return _response(host, cipher, _contact(session, principal.user_id))


# ---------- HOST-F2..F6 details and submission, HOST-R3 re-verification ----------


def submit_verification(
    session: Session,
    principal: Principal,
    data: VerificationDetailsRequest,
    cipher: FieldCipher,
    meta: RequestMeta,
) -> HostResponse:
    host = _own_host(session, principal.user_id, lock=True)
    status = host.verification_status
    if status == "SUSPENDED":
        raise _suspended()
    if status not in _SUBMITTABLE:  # pragma: no cover - every other status is listed
        raise _invalid_transition(status, "submit")

    contact = _contact(session, principal.user_id)
    missing: list[Requirement] = []
    if contact is None or not _has_verified_contact(contact):
        missing.append("contact_verification")
    if not _has_identity_document(host):
        missing.append("identity_document")
    if not data.ownership_declaration:
        missing.append("ownership_declaration")
    if missing:
        raise _incomplete(missing)

    old_identity = cipher.decrypt(host.identity_number_enc) if host.identity_number_enc else None
    old_bank = (
        cipher.decrypt(host.bank_account_reference_enc) if host.bank_account_reference_enc else None
    )
    new_bank = _bank_plain(data)
    changed: list[str] = []
    if old_identity != data.identity_number:
        host.identity_number_enc = cipher.encrypt(data.identity_number)
        changed.append("identity_number")
    if old_bank != new_bank:
        host.bank_account_reference_enc = cipher.encrypt(new_bank)
        changed.append("bank_account")
    if (
        host.ownership_declaration is not True
        or host.ownership_declaration_text != data.ownership_declaration_text
    ):
        host.ownership_declaration = True
        host.ownership_declaration_text = data.ownership_declaration_text
        changed.append("ownership_declaration")

    if not changed and status in _ALREADY_SUBMITTED:
        return _response(host, cipher, contact)  # nothing new to review

    before = _snapshot(host)
    reverification = status == "VERIFIED"
    host.verification_status = "PENDING"
    host.rejection_reason = None
    action = "host.reverification_requested" if reverification else "host.verification_submitted"
    audit.record(
        session,
        action=action,
        entity_type="host",
        entity_id=host.id,
        actor_id=principal.user_id,
        actor_role=principal.role_for(Capability.MANAGE_OWN_HOST_PROFILE),
        meta=meta,
        before=before,
        # Which details changed, never their values.
        after={**_snapshot(host), "changed": changed},
    )
    outbox.publish(
        session,
        HOST_REVERIFICATION_REQUESTED if reverification else HOST_VERIFICATION_SUBMITTED,
        _payload(host),
    )
    session.commit()
    log.info(action, host_id=str(host.id), changed=changed)
    return _response(host, cipher, contact)


# ---------- HOST-F2 / HOST-R2 documents ----------


def add_document(
    session: Session,
    principal: Principal,
    doc_type: DocumentType,
    file: CleanFile,
    storage: FileStorage,
    meta: RequestMeta,
) -> HostDocumentResponse:
    host = _own_host(session, principal.user_id, lock=True)
    if host.verification_status == "SUSPENDED":
        raise _suspended()
    if len(host.documents) >= MAX_DOCUMENTS:
        raise AppError(
            "DOCUMENT_LIMIT_REACHED",
            f"A host profile can hold at most {MAX_DOCUMENTS} documents.",
            409,
        )

    key = random_key("host-documents", file.kind.extension)
    storage.save(key, file.data)
    try:
        document = HostDocument(
            id=uuid.uuid4(),
            host_id=host.id,
            doc_type=doc_type,
            storage_path=key,
            content_type=file.kind.content_type,
            size_bytes=len(file.data),
            uploaded_at=clock.now(),
        )
        session.add(document)
        session.flush()
        audit.record(
            session,
            action="host.document_uploaded",
            entity_type="host",
            entity_id=host.id,
            actor_id=principal.user_id,
            actor_role=principal.role_for(Capability.MANAGE_OWN_HOST_PROFILE),
            meta=meta,
            after={"document_id": str(document.id), "doc_type": doc_type},
        )
        session.commit()
    except BaseException:
        session.rollback()
        storage.delete(key)
        raise
    log.info("host.document_uploaded", host_id=str(host.id), doc_type=doc_type)
    return _document_response(document)


def _stored_file(document: HostDocument) -> StoredFile:
    extension = document.storage_path.rsplit(".", 1)[-1]
    return StoredFile(
        key=document.storage_path,
        content_type=document.content_type,
        download_name=f"{document.doc_type.lower()}-{document.id}.{extension}",
    )


def _find_document(host: Host, document_id: uuid.UUID) -> HostDocument:
    for document in host.documents:
        if document.id == document_id:
            return document
    raise _document_not_found()


def open_my_document(session: Session, principal: Principal, document_id: uuid.UUID) -> StoredFile:
    host = _own_host(session, principal.user_id)
    return _stored_file(_find_document(host, document_id))


# ---------- administration (HOST-F6, HOST-R4, ADMIN-F2) ----------


def list_hosts(
    session: Session, cipher: FieldCipher, status: HostStatus | None, limit: int, offset: int
) -> AdminHostPage:
    """The verification queue: oldest change first."""
    query = select(Host).order_by(Host.updated_at, Host.id).limit(limit).offset(offset)
    if status is not None:
        query = query.where(Host.verification_status == status)
    hosts = list(session.execute(query).scalars())
    contacts = identity_service.get_users(session, [host.user_id for host in hosts])
    return AdminHostPage(
        items=[_admin_response(host, cipher, contacts.get(host.user_id)) for host in hosts],
        limit=limit,
        offset=offset,
    )


def get_host_for_admin(
    session: Session, cipher: FieldCipher, host_id: uuid.UUID
) -> AdminHostResponse:
    host = _get_host(session, host_id)
    return _admin_response(host, cipher, _contact(session, host.user_id))


def open_document_for_admin(
    session: Session,
    admin: Principal,
    host_id: uuid.UUID,
    document_id: uuid.UUID,
    meta: RequestMeta,
) -> StoredFile:
    """Admins read identity documents; each read is audited."""
    host = _get_host(session, host_id)
    document = _find_document(host, document_id)
    audit.record(
        session,
        action="host.document_viewed",
        entity_type="host",
        entity_id=host.id,
        actor_id=admin.user_id,
        actor_role=admin.role_for(Capability.ADMINISTER),
        meta=meta,
        after={"document_id": str(document.id), "doc_type": document.doc_type},
    )
    session.commit()
    return _stored_file(document)


def _not_own_profile(admin: Principal, host: Host) -> None:
    if host.user_id == admin.user_id:
        raise AppError("FORBIDDEN", "You cannot review your own host profile.", 403)


def review_host(
    session: Session,
    admin: Principal,
    host_id: uuid.UUID,
    action: ReviewAction,
    reason: str | None,
    cipher: FieldCipher,
    meta: RequestMeta,
) -> AdminHostResponse:
    host = _get_host(session, host_id, lock=True)
    _not_own_profile(admin, host)
    status = host.verification_status
    contact = _contact(session, host.user_id)
    before = _snapshot(host)

    if action == "start_review":
        if status not in {"PENDING", "SUSPENDED"}:
            raise _invalid_transition(status, action)
        host.verification_status = "UNDER_REVIEW"
        topic = HOST_REVIEW_STARTED
    elif action == "verify":
        if status != "UNDER_REVIEW":
            raise _invalid_transition(status, action)
        missing = _missing(host, contact)
        if missing:
            raise _incomplete(missing)
        host.verification_status = "VERIFIED"
        host.rejection_reason = None
        host.verified_at = clock.now()
        host.verified_by = admin.user_id
        topic = HOST_VERIFIED
    else:
        if status != "UNDER_REVIEW":
            raise _invalid_transition(status, action)
        host.verification_status = "REJECTED"
        host.rejection_reason = reason
        _clear_verification(host)
        topic = HOST_REJECTED

    audit.record(
        session,
        action=topic,
        entity_type="host",
        entity_id=host.id,
        actor_id=admin.user_id,
        actor_role=admin.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after=_snapshot(host),
    )
    outbox.publish(session, topic, _payload(host, by=str(admin.user_id)))
    session.commit()
    log.info(topic, host_id=str(host.id), admin_id=str(admin.user_id))
    return _admin_response(host, cipher, contact)


def suspend_host(
    session: Session,
    admin: Principal,
    host_id: uuid.UUID,
    reason: str,
    cipher: FieldCipher,
    meta: RequestMeta,
) -> AdminHostResponse:
    """HOST-R4: the Listing module takes the host's listings down when it sees the event."""
    host = _get_host(session, host_id, lock=True)
    _not_own_profile(admin, host)
    if host.verification_status == "SUSPENDED":
        raise _invalid_transition("SUSPENDED", "suspend")
    before = _snapshot(host)
    host.verification_status = "SUSPENDED"
    host.rejection_reason = reason
    _clear_verification(host)
    audit.record(
        session,
        action=HOST_SUSPENDED,
        entity_type="host",
        entity_id=host.id,
        actor_id=admin.user_id,
        actor_role=admin.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after=_snapshot(host),
    )
    outbox.publish(session, HOST_SUSPENDED, _payload(host, by=str(admin.user_id)))
    session.commit()
    log.info(HOST_SUSPENDED, host_id=str(host.id), admin_id=str(admin.user_id))
    return _admin_response(host, cipher, _contact(session, host.user_id))


def set_commission(
    session: Session,
    admin: Principal,
    host_id: uuid.UUID,
    commission_bps: int | None,
    reason: str,
    cipher: FieldCipher,
    meta: RequestMeta,
) -> AdminHostResponse:
    """EARN-R2: the host's own commission rate (None: the platform default). Only bookings made
    afterwards use it; each booking keeps the rate in its pricing snapshot. Audited with the
    reason; setting the rate it already has changes nothing and writes no audit row."""
    host = _get_host(session, host_id, lock=True)
    _not_own_profile(admin, host)
    if host.commission_bps != commission_bps:
        before = {"commission_bps": host.commission_bps}
        host.commission_bps = commission_bps
        audit.record(
            session,
            action=HOST_COMMISSION_SET,
            entity_type="host",
            entity_id=host.id,
            actor_id=admin.user_id,
            actor_role=admin.role_for(Capability.ADMINISTER),
            meta=meta,
            before=before,
            after={"commission_bps": commission_bps, "reason": reason},
        )
        log.info(HOST_COMMISSION_SET, host_id=str(host.id), admin_id=str(admin.user_id))
    session.commit()
    return _admin_response(host, cipher, _contact(session, host.user_id))


# ---------- for other modules ----------


def _standing(host: Host) -> HostStanding:
    return HostStanding(
        host_id=host.id,
        user_id=host.user_id,
        verification_status=host.verification_status,
        previously_verified=host.verified_at is not None,
        commission_bps=host.commission_bps,
    )


def get_standing_for_user(session: Session, user_id: uuid.UUID) -> HostStanding | None:
    host = _host_for_user(session, user_id)
    return None if host is None else _standing(host)


def get_standing(session: Session, host_id: uuid.UUID) -> HostStanding | None:
    host = session.get(Host, host_id)
    return None if host is None else _standing(host)


def get_standings(session: Session, host_ids: set[uuid.UUID]) -> dict[uuid.UUID, HostStanding]:
    if not host_ids:
        return {}
    hosts = session.execute(select(Host).where(Host.id.in_(host_ids))).scalars()
    return {host.id: _standing(host) for host in hosts}


def host_ids_hiding_listings(session: Session) -> set[uuid.UUID]:
    """Hosts whose switched-on listings must not be shown: the opposite of
    `HostStanding.listings_may_stay_live`, without hosts who never submitted their details
    (they cannot have switched a listing on). Search excludes these hosts (spec 8.4)."""
    rows = session.execute(
        select(Host.id).where(
            or_(
                Host.verification_status.in_(("SUSPENDED", "REJECTED")),
                and_(
                    Host.verification_status.in_(("PENDING", "UNDER_REVIEW")),
                    Host.verified_at.is_(None),
                ),
            )
        )
    ).scalars()
    return set(rows)


def count_verified(session: Session) -> int:
    """Hosts verified now (spec 20.3 supply)."""
    return int(
        session.scalar(
            select(func.count()).select_from(Host).where(Host.verification_status == "VERIFIED")
        )
        or 0
    )
