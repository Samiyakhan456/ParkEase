"""Identity endpoints (spec 8.1). HTTP only: rate limits, cookies and status codes here; every
rule lives in service.py.

The refresh token travels only in an HttpOnly, SameSite=Lax cookie scoped to /api/v1/auth
(spec 14.1), `Secure` in production.
"""

import contextlib
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Cookie, Query, Request, Response, status

from app.core import clock
from app.core.config import Settings
from app.core.deps import (
    AdminDep,
    MessengerDep,
    MetaDep,
    PrincipalDep,
    RateLimiterDep,
    SessionDep,
    SettingsDep,
)
from app.core.errors import AppError
from app.core.messaging import Messenger, OutgoingMessage
from app.core.rate_limit import Rule
from app.modules.identity import service
from app.modules.identity.schemas import (
    AcceptedResponse,
    AdminUserPage,
    AdminUserResponse,
    DeactivateRequest,
    ForgotPasswordRequest,
    LoginRequest,
    OtpSentResponse,
    OtpVerifyRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SuspendRequest,
    TokenResponse,
    UpdateMeRequest,
    UserResponse,
)

router = APIRouter()

REFRESH_COOKIE = "parkease_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"

# Rate limits (spec 16.3; values in docs/DECISIONS.md D13): capacity per period in seconds.
REGISTER_PER_IP = Rule("register_ip", 10, 3600)
LOGIN_PER_IP = Rule("login_ip", 20, 60)
LOGIN_PER_IDENTIFIER = Rule("login_identifier", 10, 15 * 60)
REFRESH_PER_IP = Rule("refresh_ip", 30, 60)
OTP_REQUEST_PER_USER = Rule("otp_request_user", 3, 10 * 60)
OTP_REQUEST_PER_IP = Rule("otp_request_ip", 10, 3600)
OTP_VERIFY_PER_USER = Rule("otp_verify_user", 10, 10 * 60)
FORGOT_PER_IP = Rule("forgot_ip", 10, 3600)
FORGOT_PER_IDENTIFIER = Rule("forgot_identifier", 3, 3600)
RESET_PER_IP = Rule("reset_ip", 10, 15 * 60)

RefreshCookie = Annotated[str | None, Cookie(alias=REFRESH_COOKIE, include_in_schema=False)]


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _set_refresh_cookie(
    response: Response, issued: service.IssuedSession, settings: Settings
) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        max_age=max(0, int((issued.refresh_expires_at - clock.now()).total_seconds())),
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )


def _clearing_header(settings: Settings) -> dict[str, str]:
    """The Set-Cookie header that removes the refresh cookie, for error responses."""
    response = Response()
    _clear_refresh_cookie(response, settings)
    return {"Set-Cookie": response.headers["set-cookie"]}


def _token_response(issued: service.IssuedSession) -> TokenResponse:
    return TokenResponse(
        access_token=issued.access_token, expires_in=issued.access_expires_in, user=issued.user
    )


def _send_quietly(messenger: Messenger, message: OutgoingMessage) -> None:
    """Background delivery: a failure is logged by the messenger, never shown to the client."""
    with contextlib.suppress(AppError):
        messenger.send(message)


# ---------- /auth ----------


@router.post(
    "/auth/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register with an email address or phone number (AUTH-F1)",
)
def register(
    data: RegisterRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> TokenResponse:
    limiter.enforce(REGISTER_PER_IP, _client_ip(request))
    issued = service.register(session, data, settings)
    _set_refresh_cookie(response, issued, settings)
    return _token_response(issued)


@router.post("/auth/login", response_model=TokenResponse, summary="Log in (AUTH-F3)")
def login(
    data: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> TokenResponse:
    limiter.enforce(LOGIN_PER_IP, _client_ip(request))
    limiter.enforce(LOGIN_PER_IDENTIFIER, service.normalise_identifier(data.identifier))
    issued = service.login(session, data.identifier, data.password, settings)
    _set_refresh_cookie(response, issued, settings)
    return _token_response(issued)


@router.post(
    "/auth/refresh",
    response_model=TokenResponse,
    summary="New access token from the refresh cookie; rotates the refresh token (AUTH-F4)",
)
def refresh(
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    refresh_token: RefreshCookie = None,
) -> TokenResponse:
    limiter.enforce(REFRESH_PER_IP, _client_ip(request))
    if not refresh_token:
        raise AppError("UNAUTHENTICATED", "Please sign in.", 401)
    try:
        issued = service.refresh(session, refresh_token, settings)
    except AppError as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            exc.headers = {**(exc.headers or {}), **_clearing_header(settings)}
        raise
    _set_refresh_cookie(response, issued, settings)
    return _token_response(issued)


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out: revokes the refresh token (AUTH-F3)",
)
def logout(
    session: SessionDep, settings: SettingsDep, refresh_token: RefreshCookie = None
) -> Response:
    if refresh_token:
        service.logout(session, refresh_token)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


@router.post(
    "/auth/otp/request",
    response_model=OtpSentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Text a 6-digit code to the signed-in user's phone (AUTH-F2)",
)
def request_otp(
    principal: PrincipalDep,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    messenger: MessengerDep,
) -> OtpSentResponse:
    limiter.enforce(OTP_REQUEST_PER_USER, str(principal.user_id))
    limiter.enforce(OTP_REQUEST_PER_IP, _client_ip(request))
    message, expires_in = service.request_phone_otp(session, principal.user_id, settings)
    messenger.send(message)
    return OtpSentResponse(expires_in_seconds=expires_in)


@router.post(
    "/auth/otp/verify",
    response_model=UserResponse,
    summary="Verify the phone with the texted code (AUTH-F2)",
)
def verify_otp(
    data: OtpVerifyRequest,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> UserResponse:
    limiter.enforce(OTP_VERIFY_PER_USER, str(principal.user_id))
    return service.verify_phone_otp(session, principal.user_id, data.code, settings)


@router.post(
    "/auth/password/forgot",
    response_model=AcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a password reset link (AUTH-F5); same answer whether or not the account exists",
)
def forgot_password(
    data: ForgotPasswordRequest,
    request: Request,
    background: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    messenger: MessengerDep,
) -> AcceptedResponse:
    limiter.enforce(FORGOT_PER_IP, _client_ip(request))
    limiter.enforce(FORGOT_PER_IDENTIFIER, service.normalise_identifier(data.identifier))
    message = service.request_password_reset(session, data.identifier, settings)
    if message is not None:
        # Sent after the response, so the timing does not reveal whether the account exists.
        background.add_task(_send_quietly, messenger, message)
    return AcceptedResponse(
        detail="If an account matches, a reset link is on its way. It expires in 30 minutes."
    )


@router.post(
    "/auth/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Choose a new password with a reset token (AUTH-F5); signs out every device",
)
def reset_password(
    data: ResetPasswordRequest,
    request: Request,
    session: SessionDep,
    meta: MetaDep,
    limiter: RateLimiterDep,
) -> Response:
    limiter.enforce(RESET_PER_IP, _client_ip(request))
    service.reset_password(session, data.token, data.new_password, meta)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------- /users/me ----------


@router.get("/users/me", response_model=UserResponse, summary="The signed-in user (AUTH-F6)")
def get_me(principal: PrincipalDep, session: SessionDep) -> UserResponse:
    return service.get_user(session, principal.user_id)


@router.patch(
    "/users/me",
    response_model=UserResponse,
    summary="Update name, email, phone or password (AUTH-F6, AUTH-R3)",
    description=(
        "Changing email, phone or password needs `current_password`. A new email or phone must "
        "be verified again. A new password signs out every device."
    ),
)
def update_me(
    data: UpdateMeRequest,
    response: Response,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    meta: MetaDep,
) -> UserResponse:
    user = service.update_me(session, principal.user_id, data, meta)
    if data.new_password is not None:
        _clear_refresh_cookie(response, settings)
    return user


@router.post(
    "/users/me/deactivate",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deactivate your own account (AUTH-F8, AUTH-R3)",
)
def deactivate_me(
    data: DeactivateRequest,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    meta: MetaDep,
) -> Response:
    service.deactivate_me(session, principal.user_id, data.current_password, meta)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


# ---------- /admin/users ----------


@router.get(
    "/admin/users",
    response_model=AdminUserPage,
    summary="Users by status, role or part of their name, email or phone (ADMIN-F1)",
)
def list_users(
    _: AdminDep,
    session: SessionDep,
    state: Annotated[
        Literal["ACTIVE", "SUSPENDED", "DEACTIVATED"] | None, Query(alias="status")
    ] = None,
    role: Literal["DRIVER", "HOST", "ADMIN"] | None = None,
    q: Annotated[str | None, Query(min_length=2, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> AdminUserPage:
    return service.list_users(session, state, role, q, limit, offset)


@router.post(
    "/admin/users/{user_id}/suspend",
    response_model=AdminUserResponse,
    summary="Suspend a user (AUTH-F8, admin only, audited)",
)
def suspend_user(
    user_id: uuid.UUID,
    data: SuspendRequest,
    admin: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> AdminUserResponse:
    return service.suspend_user(session, admin, user_id, data.reason, meta)


@router.post(
    "/admin/users/{user_id}/reactivate",
    response_model=AdminUserResponse,
    summary="Reactivate a suspended or deactivated user (AUTH-F8, admin only, audited)",
)
def reactivate_user(
    user_id: uuid.UUID,
    admin: AdminDep,
    session: SessionDep,
    meta: MetaDep,
) -> AdminUserResponse:
    return service.reactivate_user(session, admin, user_id, meta)
