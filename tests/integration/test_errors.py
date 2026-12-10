"""The single error envelope (spec 14.2) for every kind of failure."""

import json
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import AppError
from app.main import create_app


class Login(BaseModel):
    email: str
    password: str


def _add_test_routes(app: FastAPI) -> None:
    """Test-only routes, put ahead of the static mount at "/" so they match first."""

    @app.post("/api/v1/_test/login")
    def login(body: Login) -> dict[str, str]:
        return {"email": body.email}

    @app.get("/api/v1/_test/conflict")
    def conflict() -> None:
        raise AppError("NO_AVAILABILITY", "No free slot for the selected time.", 409, {"spot": 3})

    @app.get("/api/v1/_test/crash")
    def crash() -> None:
        raise RuntimeError("database password is hunter2")

    @app.get("/api/v1/_test/unavailable")
    def unavailable() -> None:
        raise HTTPException(status_code=503)

    @app.get("/api/v1/_test/teapot")
    def teapot() -> None:
        raise HTTPException(status_code=418)

    added = app.router.routes[-5:]
    del app.router.routes[-5:]
    app.router.routes[0:0] = added


@pytest.fixture
def app_client(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    _add_test_routes(app)
    with TestClient(app) as client:
        yield client


def _assert_envelope(response_json: dict[str, object], code: str, request_id: str) -> None:
    error = response_json["error"]
    assert isinstance(error, dict)
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == code
    assert error["request_id"] == request_id
    assert error["message"]


def test_unknown_api_path_is_not_found(app_client: TestClient) -> None:
    response = app_client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    _assert_envelope(response.json(), "NOT_FOUND", response.headers["X-Request-ID"])


def test_wrong_method_is_method_not_allowed(app_client: TestClient) -> None:
    response = app_client.post("/healthz")
    assert response.status_code == 405
    _assert_envelope(response.json(), "METHOD_NOT_ALLOWED", response.headers["X-Request-ID"])
    assert "GET" in response.headers["Allow"]


def test_validation_errors_list_fields_without_echoing_input(app_client: TestClient) -> None:
    response = app_client.post(
        "/api/v1/_test/login", json={"email": "driver@example.com", "password": 12345678901}
    )
    assert response.status_code == 422
    body = response.json()
    _assert_envelope(body, "VALIDATION_ERROR", response.headers["X-Request-ID"])
    errors = body["error"]["details"]["errors"]
    assert errors == [
        {
            "loc": ["body", "password"],
            "msg": "Input should be a valid string",
            "type": "string_type",
        }
    ]
    assert "12345678901" not in response.text


def test_app_errors_keep_their_code_status_and_details(app_client: TestClient) -> None:
    response = app_client.get("/api/v1/_test/conflict")
    assert response.status_code == 409
    body = response.json()
    _assert_envelope(body, "NO_AVAILABILITY", response.headers["X-Request-ID"])
    assert body["error"]["details"] == {"spot": 3}


def test_unexpected_errors_are_internal_error_without_leaking_details(
    capsys: pytest.CaptureFixture[str], app_client: TestClient
) -> None:
    capsys.readouterr()
    response = app_client.get("/api/v1/_test/crash")
    assert response.status_code == 500
    _assert_envelope(response.json(), "INTERNAL_ERROR", response.headers["X-Request-ID"])
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text
    # The full error is in the server log, tied to the same request id.
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    crash = [line for line in logged if line.get("event") == "request.unhandled_error"]
    assert crash and crash[0]["request_id"] == response.headers["X-Request-ID"]
    frames = crash[0]["exception"][0]["frames"]
    assert frames[-1]["name"] == "crash"
    # No local variables in logged tracebacks: they can hold headers, tokens or passwords.
    assert all("locals" not in frame for frame in frames)


def test_framework_5xx_errors_are_internal_error(app_client: TestClient) -> None:
    response = app_client.get("/api/v1/_test/unavailable")
    assert response.status_code == 503
    _assert_envelope(response.json(), "INTERNAL_ERROR", response.headers["X-Request-ID"])


def test_other_framework_errors_keep_their_status_with_a_generic_code(
    app_client: TestClient,
) -> None:
    response = app_client.get("/api/v1/_test/teapot")
    assert response.status_code == 418
    _assert_envelope(response.json(), "HTTP_ERROR", response.headers["X-Request-ID"])
