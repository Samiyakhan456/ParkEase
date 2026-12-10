"""Request body size limits (spec 16.3), answered with the standard error envelope.

Every request body is capped at a default; upload routes declare a larger cap with
`openapi_extra=max_body(n)`. The middleware reads the caps from the app's OpenAPI document, so
the cap shown in /docs is the cap enforced. A declared Content-Length over the cap is refused
before anything is read; a body sent without one is cut off as soon as it passes the cap.

(FastAPI's own `max_body_size` answers some oversized requests in plain text and reports them
as server errors, so it is not used.)
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import error_body

MAX_BODY_KEY = "x-max-body-bytes"


def max_body(max_bytes: int) -> dict[str, Any]:
    """Route option: `@router.post(..., openapi_extra=max_body(9 * MIB))`."""
    return {MAX_BODY_KEY: max_bytes}


@dataclass(frozen=True)
class _RouteLimit:
    method: str
    path: re.Pattern[str]
    max_bytes: int


def _path_pattern(template: str) -> re.Pattern[str]:
    """`/api/v1/listings/{listing_id}/images` -> a regex matching one path segment per
    parameter."""
    parts = re.split(r"(\{[^}]+\})", template)
    return re.compile(
        "^" + "".join("[^/]+" if part.startswith("{") else re.escape(part) for part in parts) + "$"
    )


class BodyLimitMiddleware:
    def __init__(
        self, app: ASGIApp, *, default_bytes: int, openapi: Callable[[], dict[str, Any]]
    ) -> None:
        self.app = app
        self.default_bytes = default_bytes
        # Read on first use: routers are added after the middleware.
        self._openapi = openapi
        self._limits: list[_RouteLimit] | None = None

    def _route_limits(self) -> list[_RouteLimit]:
        if self._limits is None:
            self._limits = [
                _RouteLimit(method.upper(), _path_pattern(path), operation[MAX_BODY_KEY])
                for path, operations in self._openapi().get("paths", {}).items()
                for method, operation in operations.items()
                if isinstance(operation, dict) and MAX_BODY_KEY in operation
            ]
        return self._limits

    def limit_for(self, method: str, path: str) -> int:
        for limit in self._route_limits():
            if method == limit.method and limit.path.match(path):
                return limit.max_bytes
        return self.default_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = self.limit_for(scope["method"], scope["path"])
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > max_bytes:
            request_id = scope.get("state", {}).get("request_id")
            response = JSONResponse(
                error_body(
                    "PAYLOAD_TOO_LARGE",
                    "The request is too large.",
                    request_id,
                    {"max_bytes": max_bytes},
                ),
                status_code=413,
            )
            await response(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_bytes:
                    # An HTTPException reaches the error handlers (413 PAYLOAD_TOO_LARGE).
                    raise HTTPException(status_code=413)
            return message

        await self.app(scope, limited_receive, send)
