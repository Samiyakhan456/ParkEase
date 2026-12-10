"""Roles, the permission matrix (spec 3.2) and access tokens (AUTH-F4, AUTH-F7).

Pure functions and data: the FastAPI dependencies that enforce them live in `app.core.deps`,
the single dependency layer every router uses.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

import jwt

from app.core import clock
from app.core.errors import AppError

ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - not a secret
_ALGORITHM = "HS256"


class Role(StrEnum):
    DRIVER = "DRIVER"
    HOST = "HOST"
    ADMIN = "ADMIN"


class Capability(StrEnum):
    """One per row of the spec 3.2 permission matrix."""

    SEARCH_LISTINGS = "search_listings"  # search / view active verified listings and ratings
    REGISTER_AND_LOG_IN = "register_and_log_in"
    BOOK_AND_PAY = "book_and_pay"  # bookings, payments, own bookings, reviews
    MANAGE_OWN_HOST_PROFILE = "manage_own_host_profile"  # become host, host verification
    MANAGE_OWN_LISTINGS = "manage_own_listings"  # listings, availability, gates, devices
    VIEW_OWN_LISTING_BUSINESS = "view_own_listing_business"  # bookings/earnings/payouts
    OVERRIDE_OWN_GATES = "override_own_gates"  # manual access override
    ADMINISTER = "administer"  # verification, suspension, refunds, disputes, risk, config, audit


# Capabilities that need no account at all.
ANONYMOUS_CAPABILITIES: frozenset[Capability] = frozenset(
    {Capability.SEARCH_LISTINGS, Capability.REGISTER_AND_LOG_IN}
)

# Spec 3.2, column by column. A user holding several roles has the union. "HOST (verified)"
# rows also need a verified host profile; that check belongs to the Host module (Gate 2).
ROLE_CAPABILITIES: dict[Role, frozenset[Capability]] = {
    Role.DRIVER: ANONYMOUS_CAPABILITIES
    | {Capability.BOOK_AND_PAY, Capability.MANAGE_OWN_HOST_PROFILE},
    Role.HOST: ANONYMOUS_CAPABILITIES
    | {
        Capability.BOOK_AND_PAY,
        Capability.MANAGE_OWN_HOST_PROFILE,
        Capability.MANAGE_OWN_LISTINGS,
        Capability.VIEW_OWN_LISTING_BUSINESS,
        Capability.OVERRIDE_OWN_GATES,
    },
    Role.ADMIN: frozenset(Capability),
}

# When several held roles grant a capability, audit rows name the strongest one.
_ROLE_PRECEDENCE = (Role.ADMIN, Role.HOST, Role.DRIVER)


@dataclass(frozen=True)
class Principal:
    """The authenticated user behind a request."""

    user_id: uuid.UUID
    roles: frozenset[Role]

    def can(self, capability: Capability) -> bool:
        return any(capability in ROLE_CAPABILITIES[role] for role in self.roles)

    def role_for(self, capability: Capability) -> Role | None:
        for role in _ROLE_PRECEDENCE:
            if role in self.roles and capability in ROLE_CAPABILITIES[role]:
                return role
        return None


def unauthenticated(message: str = "Authentication is required.") -> AppError:
    return AppError("UNAUTHENTICATED", message, 401, headers={"WWW-Authenticate": "Bearer"})


def create_access_token(
    user_id: uuid.UUID, secret: str, lifetime: timedelta
) -> tuple[str, datetime]:
    """A signed HS256 JWT and its expiry time."""
    issued_at = clock.now()
    expires_at = issued_at + lifetime
    claims = {
        "sub": str(user_id),
        "typ": ACCESS_TOKEN_TYPE,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, secret, algorithm=_ALGORITHM), expires_at


def read_access_token(token: str, secret: str) -> uuid.UUID:
    """The user id in a valid access token. Raises 401 UNAUTHENTICATED for anything forged,
    malformed or of the wrong type, and 401 TOKEN_EXPIRED once it has expired."""
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[_ALGORITHM],
            # Times are checked below against the app clock, so tests can move time.
            options={
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
                "require": ["sub", "typ", "iat", "exp"],
            },
        )
        if claims["typ"] != ACCESS_TOKEN_TYPE:
            raise unauthenticated()
        user_id = uuid.UUID(str(claims["sub"]))
        expires_at = int(claims["exp"])
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise unauthenticated() from exc
    if clock.now().timestamp() >= expires_at:
        raise AppError(
            "TOKEN_EXPIRED",
            "Your session has expired. Please sign in again.",
            401,
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
    return user_id
