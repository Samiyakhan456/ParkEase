"""Identity service (spec 8.1): the only code that changes users, roles, OTPs and tokens.

Each public function is one business operation and one transaction: it commits its state
change together with any audit row and outbox event. Messages (SMS, email) are returned to the
caller and sent after the commit, so a provider call never happens inside a transaction
(spec 16.2). No HTTP concepts here.
"""

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import audit, clock, outbox
from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal, Role, create_access_token, unauthenticated
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.messaging import OutgoingMessage
from app.modules.identity.models import OtpCode, PasswordResetToken, RefreshToken, User, UserRole
from app.modules.identity.passwords import hash_password, needs_rehash, verify_password
from app.modules.identity.schemas import (
    E164,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    AdminUserPage,
    AdminUserResponse,
    RegisterRequest,
    UpdateMeRequest,
    UserResponse,
)

log = get_logger("app.identity")

# Spec 2.3 defaults.
OTP_TTL = timedelta(minutes=5)
OTP_MAX_ATTEMPTS = 5
PASSWORD_RESET_TTL = timedelta(minutes=30)

# Outbox topics published by this module. Payloads hold ids only.
USER_REGISTERED = "identity.user_registered"
PHONE_VERIFIED = "identity.phone_verified"
PASSWORD_CHANGED = "identity.password_changed"  # noqa: S105 - not a secret
USER_DEACTIVATED = "identity.user_deactivated"
USER_SUSPENDED = "identity.user_suspended"
USER_REACTIVATED = "identity.user_reactivated"
REFRESH_TOKEN_REUSED = "identity.refresh_token_reused"  # noqa: S105 - consumed by Risk (Gate 8)


@dataclass(frozen=True)
class IssuedSession:
    """A fresh access token plus the refresh token the HTTP layer puts in a cookie."""

    access_token: str
    access_expires_in: int
    refresh_token: str
    refresh_expires_at: datetime
    user: UserResponse


# ---------- errors ----------


def _account_exists() -> AppError:
    return AppError(
        "ACCOUNT_EXISTS", "An account with this email address or phone number already exists.", 409
    )


def _account_suspended() -> AppError:
    return AppError("ACCOUNT_SUSPENDED", "This account is suspended.", 403)


def _bad_credentials() -> AppError:
    # The same answer whether or not the account exists.
    return unauthenticated("The email address, phone number or password is not correct.")


def _session_ended() -> AppError:
    return unauthenticated("Your session has ended. Please sign in again.")


def _otp_invalid() -> AppError:
    return AppError(
        "OTP_INVALID", "The code is not correct or has expired. Request a new code.", 400
    )


def _reset_token_invalid() -> AppError:
    return AppError(
        "RESET_TOKEN_INVALID",
        "This reset link is not valid or has expired. Request a new one.",
        400,
    )


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "User not found.", 404)


# ---------- helpers ----------


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _otp_hash(settings: Settings, otp_id: uuid.UUID, code: str) -> str:
    key = hmac.new(settings.jwt_secret.encode(), b"parkease-otp", hashlib.sha256).digest()
    return hmac.new(key, f"{otp_id}:{code}".encode(), hashlib.sha256).hexdigest()


def normalise_identifier(identifier: str) -> str:
    """Lowercased email, or a phone number with spaces, dashes and brackets removed."""
    value = identifier.strip()
    if "@" in value:
        return value.lower()
    return "".join(ch for ch in value if ch not in " -()")


def _find_by_identifier(session: Session, identifier: str) -> User | None:
    value = normalise_identifier(identifier)
    if "@" in value:
        return session.execute(select(User).where(User.email == value)).scalar_one_or_none()
    if E164.fullmatch(value):
        return session.execute(select(User).where(User.phone == value)).scalar_one_or_none()
    return None


def _get_user(session: Session, user_id: uuid.UUID, *, lock: bool = False) -> User:
    user = session.get(User, user_id, with_for_update=lock)
    if user is None:
        raise _not_found()
    return user


def _roles(user: User) -> frozenset[Role]:
    return frozenset(Role(r.role) for r in user.roles)


def to_response(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        phone=user.phone,
        roles=sorted(_roles(user)),
        status=user.status,  # CHECK constraint guarantees the values
        verification_status=user.verification_status,
        phone_verified_at=user.phone_verified_at,
        email_verified_at=user.email_verified_at,
        created_at=user.created_at,
    )


def _admin_response(user: User) -> AdminUserResponse:
    return AdminUserResponse(
        **to_response(user).model_dump(), suspended_reason=user.suspended_reason
    )


def _status_snapshot(user: User) -> dict[str, Any]:
    return {"status": user.status, "suspended_reason": user.suspended_reason}


def _check_current_password(user: User, current_password: str | None) -> None:
    """AUTH-R3: sensitive changes need the current password as well as a session."""
    if current_password is None:
        raise AppError(
            "FORBIDDEN",
            "Enter your current password to make this change.",
            403,
            details={"field": "current_password"},
        )
    if not verify_password(user.password_hash, current_password):
        raise AppError(
            "FORBIDDEN",
            "Your current password is not correct.",
            403,
            details={"field": "current_password"},
        )


def _new_refresh_token(
    session: Session, user_id: uuid.UUID, settings: Settings
) -> tuple[str, RefreshToken]:
    raw = secrets.token_urlsafe(32)
    token = RefreshToken(
        id=uuid.uuid4(),
        user_id=user_id,
        token_hash=_sha256(raw),
        expires_at=clock.now() + timedelta(days=settings.jwt_refresh_days),
    )
    session.add(token)
    return raw, token


def _issue_session(
    session: Session, user: User, settings: Settings
) -> tuple[IssuedSession, uuid.UUID]:
    """A new access token and refresh token; also returns the refresh token's row id."""
    lifetime = timedelta(minutes=settings.jwt_access_minutes)
    access_token, _ = create_access_token(user.id, settings.jwt_secret, lifetime)
    raw_refresh, refresh = _new_refresh_token(session, user.id, settings)
    issued = IssuedSession(
        access_token=access_token,
        access_expires_in=int(lifetime.total_seconds()),
        refresh_token=raw_refresh,
        refresh_expires_at=refresh.expires_at,
        user=to_response(user),
    )
    return issued, refresh.id


def _revoke_all_refresh_tokens(session: Session, user_id: uuid.UUID) -> None:
    session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=clock.now())
    )


def _revoke_token_family(session: Session, token_id: uuid.UUID) -> int:
    """Revoke every token this one was rotated into, directly or indirectly."""
    result = session.execute(
        text(
            """
            WITH RECURSIVE family AS (
                SELECT id, replaced_by FROM refresh_tokens WHERE id = :token_id
                UNION ALL
                SELECT t.id, t.replaced_by
                FROM refresh_tokens t JOIN family f ON t.id = f.replaced_by
            )
            UPDATE refresh_tokens SET revoked_at = :now
            WHERE id IN (SELECT id FROM family) AND revoked_at IS NULL
            """
        ),
        {"token_id": token_id, "now": clock.now()},
    )
    return int(getattr(result, "rowcount", 0) or 0)


_CONTACT_CONSTRAINTS = {"uq_users_email", "uq_users_phone"}


@contextmanager
def _contact_conflicts_as_account_exists(session: Session) -> Iterator[None]:
    """Two requests can both pass `_ensure_contact_free` and race; the unique constraint then
    rejects one of them, at whichever flush or commit comes first. Report that as
    ACCOUNT_EXISTS, not as an internal error."""
    try:
        yield
    except IntegrityError as exc:
        session.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint in _CONTACT_CONSTRAINTS:
            raise _account_exists() from exc
        raise


def _ensure_contact_free(
    session: Session, *, email: str | None, phone: str | None, exclude: uuid.UUID | None = None
) -> None:
    for column, value in ((User.email, email), (User.phone, phone)):
        if value is None:
            continue
        query = select(User.id).where(column == value)
        if exclude is not None:
            query = query.where(User.id != exclude)
        if session.execute(query).first() is not None:
            raise _account_exists()


# ---------- the principal loader (registered on the app by main.py) ----------


def load_principal(session: Session, user_id: uuid.UUID) -> Principal:
    """AUTH-R2: checked on every authenticated request, so suspension takes effect at once."""
    user = session.get(User, user_id)
    if user is None or user.status == "DEACTIVATED":
        raise unauthenticated()
    if user.status == "SUSPENDED":
        raise _account_suspended()
    return Principal(user_id=user.id, roles=_roles(user))


# ---------- AUTH-F1 registration, AUTH-F3/F4 sessions ----------


def register(session: Session, data: RegisterRequest, settings: Settings) -> IssuedSession:
    _ensure_contact_free(session, email=data.email, phone=data.phone)
    user = User(
        id=uuid.uuid4(),
        name=data.name,
        email=data.email,
        phone=data.phone,
        password_hash=hash_password(data.password),
        roles=[UserRole(role=Role.DRIVER.value)],  # AUTH-R1: hosting adds HOST later
    )
    with _contact_conflicts_as_account_exists(session):
        session.add(user)
        session.flush()
        issued, _ = _issue_session(session, user, settings)
        outbox.publish(session, USER_REGISTERED, {"user_id": str(user.id)})
        session.commit()
    log.info("auth.registered", user_id=str(user.id))
    return issued


def login(session: Session, identifier: str, password: str, settings: Settings) -> IssuedSession:
    user = _find_by_identifier(session, identifier)
    if not verify_password(user.password_hash if user else None, password) or user is None:
        log.info("auth.login_failed")
        raise _bad_credentials()
    if user.status == "DEACTIVATED":
        raise _bad_credentials()
    if user.status == "SUSPENDED":
        raise _account_suspended()
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    issued, _ = _issue_session(session, user, settings)
    session.commit()
    log.info("auth.logged_in", user_id=str(user.id))
    return issued


def refresh(session: Session, raw_token: str, settings: Settings) -> IssuedSession:
    """Rotate a refresh token (AUTH-F4). Presenting a token that was already rotated is reuse:
    the whole family is revoked and a REFRESH_TOKEN_REUSED event is published."""
    token = session.execute(
        select(RefreshToken).where(RefreshToken.token_hash == _sha256(raw_token)).with_for_update()
    ).scalar_one_or_none()
    if token is None:
        raise _session_ended()
    if token.revoked_at is not None:
        if token.replaced_by is not None:
            revoked = _revoke_token_family(session, token.id)
            outbox.publish(
                session,
                REFRESH_TOKEN_REUSED,
                {"user_id": str(token.user_id), "token_id": str(token.id)},
            )
            session.commit()
            log.warning(
                "auth.refresh_token_reused", user_id=str(token.user_id), revoked_tokens=revoked
            )
        raise _session_ended()
    if token.expires_at <= clock.now():
        raise AppError("TOKEN_EXPIRED", "Your session has expired. Please sign in again.", 401)

    user = _get_user(session, token.user_id)
    if user.status == "SUSPENDED":
        raise _account_suspended()
    if user.status != "ACTIVE":
        raise _session_ended()
    issued, replacement_id = _issue_session(session, user, settings)
    token.revoked_at = clock.now()
    token.replaced_by = replacement_id
    session.commit()
    return issued


def logout(session: Session, raw_token: str) -> None:
    """AUTH-F3: revoke the refresh token. Unknown or already revoked tokens are ignored."""
    session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == _sha256(raw_token), RefreshToken.revoked_at.is_(None))
        .values(revoked_at=clock.now())
    )
    session.commit()


# ---------- AUTH-F2 phone verification ----------


def request_phone_otp(
    session: Session, user_id: uuid.UUID, settings: Settings
) -> tuple[OutgoingMessage, int]:
    """Create a 6-digit code for the user's phone. Earlier unused codes stop working."""
    user = _get_user(session, user_id, lock=True)
    if user.phone is None:
        raise AppError("VALIDATION_ERROR", "Add a phone number to your profile first.", 400)
    if user.phone_verified_at is not None:
        raise AppError("PHONE_ALREADY_VERIFIED", "Your phone number is already verified.", 409)
    now = clock.now()
    session.execute(
        update(OtpCode)
        .where(OtpCode.user_id == user.id, OtpCode.consumed_at.is_(None))
        .values(consumed_at=now)
    )
    code = f"{secrets.randbelow(10**6):06d}"
    otp = OtpCode(id=uuid.uuid4(), user_id=user.id, phone=user.phone, expires_at=now + OTP_TTL)
    otp.code_hash = _otp_hash(settings, otp.id, code)
    session.add(otp)
    user.verification_status = "PENDING"
    session.commit()
    minutes = int(OTP_TTL.total_seconds() // 60)
    message = OutgoingMessage(
        channel="SMS",
        to=user.phone,
        subject="",
        body=(
            f"Your ParkEase verification code is {code}. It expires in {minutes} minutes. "
            "Never share this code."
        ),
        purpose="phone_otp",
    )
    return message, int(OTP_TTL.total_seconds())


def verify_phone_otp(
    session: Session, user_id: uuid.UUID, code: str, settings: Settings
) -> UserResponse:
    user = _get_user(session, user_id, lock=True)
    otp = session.execute(
        select(OtpCode)
        .where(OtpCode.user_id == user.id, OtpCode.consumed_at.is_(None))
        .order_by(OtpCode.created_at.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    now = clock.now()
    if (
        otp is None
        or otp.expires_at <= now
        or otp.attempts >= OTP_MAX_ATTEMPTS
        or otp.phone != user.phone
    ):
        raise _otp_invalid()
    if not hmac.compare_digest(otp.code_hash, _otp_hash(settings, otp.id, code)):
        otp.attempts += 1
        session.commit()  # the failed attempt counts even though we raise
        raise _otp_invalid()
    otp.consumed_at = now
    user.phone_verified_at = now
    user.verification_status = "VERIFIED"
    outbox.publish(session, PHONE_VERIFIED, {"user_id": str(user.id)})
    session.commit()
    return to_response(user)


# ---------- AUTH-F5 password reset ----------


def request_password_reset(
    session: Session, identifier: str, settings: Settings
) -> OutgoingMessage | None:
    """A single-use, expiring reset link sent to the email or phone the user typed. Returns
    None (and the caller answers exactly as on success) when no active account matches."""
    user = _find_by_identifier(session, identifier)
    if user is None or user.status != "ACTIVE":
        return None
    now = clock.now()
    session.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
        .values(used_at=now)  # earlier links stop working
    )
    raw = secrets.token_urlsafe(32)
    session.add(
        PasswordResetToken(
            user_id=user.id, token_hash=_sha256(raw), expires_at=now + PASSWORD_RESET_TTL
        )
    )
    session.commit()
    link = f"{settings.public_base_url.rstrip('/')}/reset.html?token={raw}"
    minutes = int(PASSWORD_RESET_TTL.total_seconds() // 60)
    by_email = "@" in normalise_identifier(identifier)
    to = user.email if by_email else user.phone
    if to is None:  # pragma: no cover - the identifier matched this very column
        return None
    return OutgoingMessage(
        channel="EMAIL" if by_email else "SMS",
        to=to,
        subject="Reset your ParkEase password",
        body=(
            f"Use this link within {minutes} minutes to choose a new ParkEase password:\n{link}\n\n"
            "If you did not ask for this, ignore this message: your password stays the same."
        ),
        purpose="password_reset",
    )


def reset_password(session: Session, raw_token: str, new_password: str, meta: RequestMeta) -> None:
    token = session.execute(
        select(PasswordResetToken)
        .where(PasswordResetToken.token_hash == _sha256(raw_token))
        .with_for_update()
    ).scalar_one_or_none()
    if token is None or token.used_at is not None or token.expires_at <= clock.now():
        raise _reset_token_invalid()
    user = _get_user(session, token.user_id, lock=True)
    if user.status != "ACTIVE":
        raise _reset_token_invalid()
    user.password_hash = hash_password(new_password)
    token.used_at = clock.now()
    _revoke_all_refresh_tokens(session, user.id)  # every device signs in again
    audit.record(
        session,
        action="user.password_reset",
        entity_type="user",
        entity_id=user.id,
        actor_id=user.id,
        actor_role=None,
        meta=meta,
    )
    outbox.publish(session, PASSWORD_CHANGED, {"user_id": str(user.id)})
    session.commit()


# ---------- AUTH-F6 profile, AUTH-F8 deactivation ----------


def get_user(session: Session, user_id: uuid.UUID) -> UserResponse:
    return to_response(_get_user(session, user_id))


def update_me(
    session: Session, user_id: uuid.UUID, data: UpdateMeRequest, meta: RequestMeta
) -> UserResponse:
    with _contact_conflicts_as_account_exists(session):
        return _update_me(session, user_id, data, meta)


def _update_me(
    session: Session, user_id: uuid.UUID, data: UpdateMeRequest, meta: RequestMeta
) -> UserResponse:
    user = _get_user(session, user_id, lock=True)
    email_changes = data.email is not None and data.email != user.email
    phone_changes = data.phone is not None and data.phone != user.phone
    if email_changes or phone_changes or data.new_password is not None:
        _check_current_password(user, data.current_password)

    if data.name is not None:
        user.name = data.name
    contact_before = {"email": user.email, "phone": user.phone}
    if email_changes or phone_changes:
        _ensure_contact_free(
            session,
            email=data.email if email_changes else None,
            phone=data.phone if phone_changes else None,
            exclude=user.id,
        )
    if email_changes:
        user.email = data.email
        user.email_verified_at = None  # re-triggers verification
    if phone_changes:
        user.phone = data.phone
        user.phone_verified_at = None
        user.verification_status = "NOT_SUBMITTED"
        session.execute(
            update(OtpCode)
            .where(OtpCode.user_id == user.id, OtpCode.consumed_at.is_(None))
            .values(consumed_at=clock.now())
        )
    if email_changes or phone_changes:
        audit.record(
            session,
            action="user.contact_changed",
            entity_type="user",
            entity_id=user.id,
            actor_id=user.id,
            actor_role=None,
            meta=meta,
            before=contact_before,
            after={"email": user.email, "phone": user.phone},
        )
    if data.new_password is not None:
        user.password_hash = hash_password(data.new_password)
        _revoke_all_refresh_tokens(session, user.id)
        audit.record(
            session,
            action="user.password_changed",
            entity_type="user",
            entity_id=user.id,
            actor_id=user.id,
            actor_role=None,
            meta=meta,
        )
        outbox.publish(session, PASSWORD_CHANGED, {"user_id": str(user.id)})
    session.commit()
    return to_response(user)


def deactivate_me(
    session: Session, user_id: uuid.UUID, current_password: str, meta: RequestMeta
) -> None:
    user = _get_user(session, user_id, lock=True)
    _check_current_password(user, current_password)
    before = _status_snapshot(user)
    user.status = "DEACTIVATED"
    _revoke_all_refresh_tokens(session, user.id)
    audit.record(
        session,
        action="user.deactivated",
        entity_type="user",
        entity_id=user.id,
        actor_id=user.id,
        actor_role=None,
        meta=meta,
        before=before,
        after=_status_snapshot(user),
    )
    outbox.publish(session, USER_DEACTIVATED, {"user_id": str(user.id)})
    session.commit()


# ---------- ADMIN-F1 user lookup ----------


def list_users(
    session: Session,
    status: str | None,
    role: str | None,
    query: str | None,
    limit: int,
    offset: int,
) -> AdminUserPage:
    """Users by status and role; `query` matches part of the name, email or phone (case
    ignored), or is a user's whole id (so the admin console can link to a user). Newest
    first."""
    conditions: list[ColumnElement[bool]] = []
    if status is not None:
        conditions.append(User.status == status)
    if role is not None:
        conditions.append(
            User.id.in_(select(UserRole.user_id).where(UserRole.role == role).scalar_subquery())
        )
    if query:
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        matches: list[ColumnElement[bool]] = [
            User.name.ilike(pattern),
            User.email.ilike(pattern),
            User.phone.ilike(pattern),
        ]
        with suppress(ValueError):  # not an id: the text matches alone
            matches.append(User.id == uuid.UUID(query.strip()))
        conditions.append(or_(*matches))
    total = session.scalar(select(func.count()).select_from(User).where(*conditions)) or 0
    users = session.execute(
        select(User)
        .where(*conditions)
        .order_by(User.created_at.desc(), User.id)
        .limit(limit)
        .offset(offset)
    ).scalars()
    return AdminUserPage(
        items=[_admin_response(user) for user in users], limit=limit, offset=offset, total=total
    )


# ---------- AUTH-F8 suspension by an admin (AUTH-R4: audited) ----------


def suspend_user(
    session: Session, admin: Principal, user_id: uuid.UUID, reason: str, meta: RequestMeta
) -> AdminUserResponse:
    if user_id == admin.user_id:
        raise AppError("FORBIDDEN", "You cannot suspend your own account.", 403)
    user = _get_user(session, user_id, lock=True)
    if user.status != "ACTIVE":
        raise AppError("INVALID_TRANSITION", f"A {user.status} account cannot be suspended.", 409)
    before = _status_snapshot(user)
    user.status = "SUSPENDED"
    user.suspended_reason = reason
    _revoke_all_refresh_tokens(session, user.id)
    audit.record(
        session,
        action="user.suspended",
        entity_type="user",
        entity_id=user.id,
        actor_id=admin.user_id,
        actor_role=admin.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after=_status_snapshot(user),
    )
    outbox.publish(session, USER_SUSPENDED, {"user_id": str(user.id), "by": str(admin.user_id)})
    session.commit()
    log.info("admin.user_suspended", user_id=str(user.id), admin_id=str(admin.user_id))
    return _admin_response(user)


def reactivate_user(
    session: Session, admin: Principal, user_id: uuid.UUID, meta: RequestMeta
) -> AdminUserResponse:
    user = _get_user(session, user_id, lock=True)
    if user.status == "ACTIVE":
        raise AppError("INVALID_TRANSITION", "This account is already active.", 409)
    before = _status_snapshot(user)
    user.status = "ACTIVE"
    user.suspended_reason = None
    audit.record(
        session,
        action="user.reactivated",
        entity_type="user",
        entity_id=user.id,
        actor_id=admin.user_id,
        actor_role=admin.role_for(Capability.ADMINISTER),
        meta=meta,
        before=before,
        after=_status_snapshot(user),
    )
    outbox.publish(session, USER_REACTIVATED, {"user_id": str(user.id), "by": str(admin.user_id)})
    session.commit()
    log.info("admin.user_reactivated", user_id=str(user.id), admin_id=str(admin.user_id))
    return _admin_response(user)


# ---------- for other modules (no commit: they run inside the caller's transaction) ----------


def grant_role(session: Session, user_id: uuid.UUID, role: Role) -> bool:
    """Add `role` to the user (e.g. HOST when they register as a host, HOST-F1). Flushes but
    does not commit, so the caller's operation stays one transaction. Returns False if the
    user already held the role."""
    user = _get_user(session, user_id, lock=True)
    if role in _roles(user):
        return False
    user.roles.append(UserRole(role=role.value))
    session.flush()
    return True


def get_users(session: Session, user_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, UserResponse]:
    """Several users at once (admin queues), keyed by id. Unknown ids are left out."""
    if not user_ids:
        return {}
    users = session.execute(select(User).where(User.id.in_(set(user_ids)))).scalars()
    return {user.id: to_response(user) for user in users}


# ---------- operator tooling (CLI) ----------


def find_user_id_by_email(session: Session, email: str) -> uuid.UUID | None:
    return session.execute(
        select(User.id).where(User.email == email.strip().lower())
    ).scalar_one_or_none()


def create_admin(
    session: Session, *, email: str, name: str, password: str | None
) -> tuple[uuid.UUID, bool]:
    """Create an ADMIN account, or grant ADMIN to an existing account with this email (its
    password is left unchanged, so `password` may be None). Returns (user id, created)."""
    email = email.strip().lower()
    user = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
    created = user is None
    if user is None:
        if password is None or len(password) < PASSWORD_MIN_LENGTH:
            raise AppError(
                "VALIDATION_ERROR",
                f"The password needs at least {PASSWORD_MIN_LENGTH} characters.",
                400,
            )
        user = User(
            id=uuid.uuid4(),
            name=name,
            email=email,
            password_hash=hash_password(password),
            roles=[UserRole(role=Role.ADMIN.value)],
        )
        session.add(user)
    elif Role.ADMIN not in _roles(user):
        user.roles.append(UserRole(role=Role.ADMIN.value))
    session.flush()
    audit.record(
        session,
        action="user.admin_created" if created else "user.admin_granted",
        entity_type="user",
        entity_id=user.id,
        actor_id=None,
        actor_role=None,
        meta=audit.SYSTEM,
        after={"roles": sorted(r.value for r in _roles(user))},
    )
    session.commit()
    return user.id, created


def set_password(session: Session, *, emails: Collection[str], password: str) -> int:
    """Operator command (`make demo`): give these accounts a password typed at the terminal,
    signing their devices out. Unknown emails are skipped. Returns how many were set."""
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise AppError(
            "VALIDATION_ERROR",
            f"The password needs {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters.",
            400,
        )
    wanted = sorted({email.strip().lower() for email in emails})
    users = session.execute(
        select(User).where(User.email.in_(wanted)).order_by(User.email).with_for_update()
    ).scalars()
    count = 0
    password_hash = hash_password(password)
    for user in users:
        user.password_hash = password_hash
        _revoke_all_refresh_tokens(session, user.id)
        audit.record(
            session,
            action="user.password_set",
            entity_type="user",
            entity_id=user.id,
            actor_id=None,
            actor_role=None,
            meta=audit.SYSTEM,
        )
        count += 1
    session.commit()
    return count
