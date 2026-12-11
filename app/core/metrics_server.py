"""The worker's `/metrics` (spec 16.4). The worker counts outbox events, jobs, payouts,
notifications and risk flags in its own process, so it serves its own registry on
`WORKER_METRICS_HOST:WORKER_METRICS_PORT`, with the API's rule: with `METRICS_TOKEN` set it
requires "Authorization: Bearer <token>"; in production without a token it is not served."""

import hmac
import threading
from collections.abc import Callable, Iterable
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

StartResponse = Callable[[str, list[tuple[str, str]]], Any]


class _Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class _Quiet(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # no access log lines
        pass


def metrics_app(token: str) -> Callable[[dict[str, Any], StartResponse], Iterable[bytes]]:
    expected = f"Bearer {token}".encode()

    def app(environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        if environ.get("PATH_INFO") != "/metrics":
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not found."]
        supplied = str(environ.get("HTTP_AUTHORIZATION", "")).encode()
        if token and not hmac.compare_digest(supplied, expected):
            start_response("401 Unauthorized", [("Content-Type", "text/plain")])
            return [b"A metrics token is required."]
        body = generate_latest()
        start_response(
            "200 OK", [("Content-Type", CONTENT_TYPE_LATEST), ("Content-Length", str(len(body)))]
        )
        return [body]

    return app


def start_metrics_server(host: str, port: int, token: str) -> WSGIServer:
    """Serve in a daemon thread; stop with `shutdown()` then `server_close()`."""
    server = make_server(host, port, metrics_app(token), server_class=_Server, handler_class=_Quiet)
    threading.Thread(target=server.serve_forever, name="metrics-server", daemon=True).start()
    return server
