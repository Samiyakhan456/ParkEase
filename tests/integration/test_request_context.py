"""Request ids (spec 14.1 and 6.4): accepted or generated, echoed, and on every log line."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_generates_a_request_id_when_none_is_sent(client: TestClient) -> None:
    response = client.get("/healthz")
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


def test_echoes_a_valid_incoming_request_id(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": "scan-42.gate_7:abc"})
    assert response.headers["X-Request-ID"] == "scan-42.gate_7:abc"


@pytest.mark.parametrize("bad", ["has spaces in it", "x" * 129, "semi;colon", "<script>"])
def test_replaces_an_invalid_incoming_request_id(client: TestClient, bad: str) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": bad})
    assert response.headers["X-Request-ID"] != bad
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


def test_each_request_is_logged_as_json_with_its_request_id(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(create_app(settings)) as client:
        capsys.readouterr()
        response = client.get("/healthz?pincode=400050", headers={"X-Request-ID": "trace-me-1"})
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    request_lines = [line for line in lines if line.get("event") == "request"]
    assert request_lines, lines
    entry = request_lines[-1]
    assert entry["request_id"] == "trace-me-1" == response.headers["X-Request-ID"]
    assert entry["status"] == 200
    assert entry["path"] == "/healthz"
    assert "timestamp" in entry and "duration_ms" in entry
    # The query string (which can hold personal data) is not logged.
    assert "400050" not in json.dumps(lines)
