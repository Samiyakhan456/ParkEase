"""Security headers on every response (spec sections 15.1 and 16.3).

The site gets a strict Content Security Policy: scripts, styles and data only from this origin,
plus Google Fonts (the landing page's Exo 2) and OpenStreetMap tiles (the search map, Gate 3).
Swagger UI at /docs loads its assets from a CDN and starts with an inline script, so it gets a
looser policy of its own.

API answers are personal (bookings, passes, notifications) or change by the second, so the
browser must not store them: `Cache-Control: no-store` unless a route sets its own. Without
it, Back/Forward could show a page built from an old answer (found in Gate 7: a notification
read a moment earlier came back unread).

The site's own pages, scripts and styles get `Cache-Control: no-cache`: the browser keeps them
but asks each time whether they changed (a 304 when not, by their ETag). Without it, after an
update a browser could run a new page with an old script or stylesheet (found in Gate 9a: the
new header menu showed on wide screens under a cached stylesheet; D81). Uploaded photos under
/media have random, never-reused names, so they keep the browser's own caching.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SITE_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data: https://tile.openstreetmap.org https://*.tile.openstreetmap.org",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

DOCS_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
        "img-src 'self' data: https://fastapi.tiangolo.com",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors 'none'",
    ]
)

_DOCS_PATHS = ("/docs", "/docs/oauth2-redirect")

_COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(self), geolocation=(self), microphone=()",
}


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        csp = DOCS_CSP if scope["path"] in _DOCS_PATHS else SITE_CSP
        api = scope["path"].startswith("/api/")
        site = not api and not scope["path"].startswith("/media/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = csp
                for name, value in _COMMON_HEADERS.items():
                    headers[name] = value
                if api and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
                elif site and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_with_headers)
