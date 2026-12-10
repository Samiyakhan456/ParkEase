"""Request body size limits (spec 16.3): the standard error envelope, never a server error."""

import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.uploads import DOCUMENT_MAX_BYTES, PHOTO_MAX_BYTES
from app.main import MAX_JSON_BODY_BYTES
from tests.factories import bearer, create_user

API = "/api/v1"


def test_oversized_json_body_is_refused_before_reading(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    body = b'{"identifier": "' + b"a" * MAX_JSON_BODY_BYTES + b'", "password": "x"}'
    response = client.post(
        f"{API}/auth/login",
        content=body,
        headers={"content-type": "application/json", "X-Request-ID": "big-body-1"},
    )
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "PAYLOAD_TOO_LARGE"
    assert error["details"] == {"max_bytes": MAX_JSON_BODY_BYTES}
    assert error["request_id"] == "big-body-1"
    assert "request.unhandled_error" not in caplog.text


def test_streamed_body_without_length_is_cut_off(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    def chunks() -> Iterator[bytes]:
        yield b'{"identifier": "'
        for _ in range(20):
            yield b"a" * 64 * 1024
        yield b'", "password": "x"}'

    response = client.post(
        f"{API}/auth/login", content=chunks(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert "request.unhandled_error" not in caplog.text


def test_upload_routes_have_their_own_larger_limit(
    client: TestClient, settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    headers = bearer(settings, create_user(session_factory))
    client.post(f"{API}/hosts", headers=headers)
    # 2 MB: over the JSON default, within the document limit, so the file checks answer.
    response = client.post(
        f"{API}/hosts/me/documents",
        headers=headers,
        data={"doc_type": "OTHER"},
        files={"file": ("x.txt", b"x" * 2 * 1024 * 1024, "text/plain")},
    )
    assert response.status_code == 415


def test_limits_are_published_in_the_openapi_document(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert paths[f"{API}/hosts/me/documents"]["post"]["x-max-body-bytes"] > DOCUMENT_MAX_BYTES
    assert paths[f"{API}/listings/{{listing_id}}/images"]["post"]["x-max-body-bytes"] > (
        PHOTO_MAX_BYTES
    )
