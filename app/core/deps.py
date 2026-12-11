"""FastAPI dependencies shared by every router: the database session, settings, request meta,
and the single authentication/authorization layer (spec 3.2, AUTH-F7).

Who a token belongs to is decided by the Identity module, which registers a principal loader
on `app.state` at start-up; core never imports a domain module. The loader also enforces the
account-status check on every request (AUTH-R2).
"""

import uuid
from collections.abc import Callable, Iterator
from typing import Annotated, Protocol, cast

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.audit import RequestMeta
from app.core.auth import Capability, Principal, read_access_token, unauthenticated
from app.core.config import Settings
from app.core.crypto import FieldCipher
from app.core.errors import AppError
from app.core.idempotency import IdempotencyCache
from app.core.locks import Locks
from app.core.messaging import Messenger
from app.core.rate_limit import RateLimiter
from app.core.storage import FileStorage


class PrincipalLoader(Protocol):
    def __call__(self, session: Session, user_id: uuid.UUID) -> Principal:
        """Return the principal for an active user, or raise AppError (401/403)."""
        ...


def get_session(request: Request) -> Iterator[Session]:
    """One session per request. Services commit; anything uncommitted is rolled back here."""
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_app_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_request_meta(request: Request) -> RequestMeta:
    return RequestMeta.from_client(
        getattr(request.state, "request_id", None),
        request.client.host if request.client else None,
    )


def get_rate_limiter(request: Request) -> RateLimiter:
    return cast(RateLimiter, request.app.state.rate_limiter)


def get_locks(request: Request) -> Locks:
    return cast(Locks, request.app.state.locks)


def get_idempotency_cache(request: Request) -> IdempotencyCache:
    return cast(IdempotencyCache, request.app.state.idempotency_cache)


def get_messenger(request: Request) -> Messenger:
    return cast(Messenger, request.app.state.messenger)


def get_field_cipher(request: Request) -> FieldCipher:
    return cast(FieldCipher, request.app.state.field_cipher)


def get_public_storage(request: Request) -> FileStorage:
    """Served at /media: listing photos."""
    return cast(FileStorage, request.app.state.public_storage)


def get_private_storage(request: Request) -> FileStorage:
    """Never served statically: verification documents (HOST-R2)."""
    return cast(FileStorage, request.app.state.private_storage)


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
MetaDep = Annotated[RequestMeta, Depends(get_request_meta)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
LocksDep = Annotated[Locks, Depends(get_locks)]
IdempotencyCacheDep = Annotated[IdempotencyCache, Depends(get_idempotency_cache)]
MessengerDep = Annotated[Messenger, Depends(get_messenger)]
FieldCipherDep = Annotated[FieldCipher, Depends(get_field_cipher)]
PublicStorageDep = Annotated[FileStorage, Depends(get_public_storage)]
PrivateStorageDep = Annotated[FileStorage, Depends(get_private_storage)]

_bearer = HTTPBearer(auto_error=False, description="Access token from /api/v1/auth/login")


def optional_principal(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal | None:
    if credentials is None:
        return None
    user_id = read_access_token(credentials.credentials, settings.jwt_secret)
    loader = cast(PrincipalLoader, request.app.state.principal_loader)
    try:
        return loader(session, user_id)
    finally:
        # End this read now. Dependencies and the endpoint run on separate worker threads; a
        # request that kept the connection while waiting for its endpoint's thread could
        # deadlock under load: every thread waiting for a connection that a request waiting
        # for a thread holds (found by the 100-parallel booking test, spec 10).
        session.rollback()


OptionalPrincipalDep = Annotated[Principal | None, Depends(optional_principal)]


def current_principal(
    principal: OptionalPrincipalDep,
) -> Principal:
    if principal is None:
        raise unauthenticated()
    return principal


def require(capability: Capability) -> Callable[[Principal], Principal]:
    """Dependency factory: the caller must hold a role granting `capability` (spec 3.2)."""

    def dependency(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if not principal.can(capability):
            raise AppError("FORBIDDEN", "You do not have permission to do this.", 403)
        return principal

    return dependency


PrincipalDep = Annotated[Principal, Depends(current_principal)]
AdminDep = Annotated[Principal, Depends(require(Capability.ADMINISTER))]
