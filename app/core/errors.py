"""The single error envelope (spec section 14.2) and the handlers that produce it.

    {"error": {"code": "...", "message": "...", "details": {}, "request_id": "..."}}

Unexpected exceptions are turned into INTERNAL_ERROR by the request-context middleware, so a
stack trace never reaches the client.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """An expected error, returned to the client in the standard envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        # Response headers, e.g. Retry-After on RATE_LIMITED, WWW-Authenticate on 401.
        self.headers = headers


# Codes for errors raised by the framework itself (unknown path, wrong method, ...).
_HTTP_STATUS_ERRORS: dict[int, tuple[str, str]] = {
    400: ("VALIDATION_ERROR", "The request is not valid."),
    401: ("UNAUTHENTICATED", "Authentication is required."),
    403: ("FORBIDDEN", "You do not have permission to do this."),
    404: ("NOT_FOUND", "Not found."),
    405: ("METHOD_NOT_ALLOWED", "This method is not allowed here."),
    413: ("PAYLOAD_TOO_LARGE", "The request is too large."),
    429: ("RATE_LIMITED", "Too many requests. Try again shortly."),
}
INTERNAL_ERROR = ("INTERNAL_ERROR", "Something went wrong on our side. Please try again.")


def error_body(
    code: str, message: str, request_id: str | None, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        }
    }


def _request_id(request: Request) -> str | None:
    request_id: str | None = getattr(request.state, "request_id", None)
    return request_id


async def _app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):  # pragma: no cover - registered for this type only
        raise exc
    return JSONResponse(
        error_body(exc.code, exc.message, _request_id(request), exc.details),
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(
        exc, StarletteHTTPException
    ):  # pragma: no cover - registered for this type only
        raise exc
    if exc.status_code in _HTTP_STATUS_ERRORS:
        code, message = _HTTP_STATUS_ERRORS[exc.status_code]
    elif exc.status_code >= 500:
        code, message = INTERNAL_ERROR
    else:
        code, message = "HTTP_ERROR", "The request could not be completed."
    return JSONResponse(
        error_body(code, message, _request_id(request)),
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(
        exc, RequestValidationError
    ):  # pragma: no cover - registered for this type only
        raise exc
    # Location, message and type only: the submitted values (which may be passwords or
    # personal data) are never echoed back.
    errors = [
        {"loc": list(error.get("loc", ())), "msg": error.get("msg", ""), "type": error.get("type")}
        for error in exc.errors()
    ]
    return JSONResponse(
        error_body(
            "VALIDATION_ERROR",
            "Some fields are missing or not valid.",
            _request_id(request),
            {"errors": errors},
        ),
        status_code=422,
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
