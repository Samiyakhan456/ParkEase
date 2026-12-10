"""Request context middleware: request ids, the access log line, latency metrics, and the
last-resort INTERNAL_ERROR response.

`X-Request-ID` is accepted from the client when it looks like an id, otherwise generated, and
echoed on every response (spec section 14.1). It is bound to the log context so every line
logged while handling the request carries it.
"""

import re
import time
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import INTERNAL_ERROR, error_body
from app.core.logging import get_logger
from app.core.metrics import HTTP_REQUEST_DURATION

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

log = get_logger("app.request")


def _incoming_request_id(scope: Scope) -> str | None:
    value = Headers(scope=scope).get(REQUEST_ID_HEADER)
    if value and _VALID_REQUEST_ID.fullmatch(value):
        return value
    return None


def _route_label(scope: Scope) -> str:
    """The matched route template, so metrics do not get one series per URL."""
    route = scope.get("route")
    if isinstance(route, Mount) or isinstance(scope.get("endpoint"), StaticFiles):
        return "static"
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        started_at = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            log.exception("request.unhandled_error", method=scope["method"], path=scope["path"])
            if response_started:
                raise
            status = 500
            code, message = INTERNAL_ERROR
            response = JSONResponse(
                error_body(code, message, request_id),
                status_code=500,
                headers={REQUEST_ID_HEADER: request_id},
            )
            await response(scope, receive, send)
        finally:
            duration = time.perf_counter() - started_at
            HTTP_REQUEST_DURATION.labels(
                method=scope["method"], route=_route_label(scope), status=str(status)
            ).observe(duration)
            # Path only: query strings can carry personal data (pincodes, landmarks).
            log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round(duration * 1000, 2),
            )
            structlog.contextvars.clear_contextvars()
