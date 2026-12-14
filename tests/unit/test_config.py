"""Settings come from the environment. Every secret is required in every environment, with no
built-in value (DECISIONS D89)."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.core import config
from app.core.config import Settings
from tests.fixed_secrets import (
    TEST_FIELD_ENCRYPTION_KEY,
    TEST_JWT_SECRET,
    TEST_MOCK_WEBHOOK_SECRET,
    TEST_ONLY_VALUES,
    TEST_QR_SECRET,
)

STRONG_SECRET = "s3cret-" * 6
FIELD_KEY = Fernet.generate_key().decode()
SECRET_NAMES = ["JWT_SECRET", "FIELD_ENCRYPTION_KEY", "MOCK_WEBHOOK_SECRET", "QR_SECRETS"]
ENVIRONMENTS = ["development", "test", "production"]
EXAMPLE_ENV = Path(__file__).resolve().parents[2] / ".env.example"


def _set_valid_secrets(monkeypatch: pytest.MonkeyPatch, environment: str) -> None:
    """Valid values that are not the public test-only ones, so production accepts them too."""
    monkeypatch.setenv("ENV", environment)
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", FIELD_KEY)
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", STRONG_SECRET + "w")
    monkeypatch.setenv("QR_SECRETS", json.dumps({"k1": STRONG_SECRET + "q"}))
    monkeypatch.setenv("QR_ACTIVE_KID", "k1")


def test_settings_read_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    monkeypatch.setenv("REDIS_URL", "")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    monkeypatch.setenv("JWT_ACCESS_MINUTES", "5")
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", FIELD_KEY)
    monkeypatch.setenv("STORAGE_DIR", "/srv/media")
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", STRONG_SECRET)
    monkeypatch.setenv("PAYMENT_POLICY", "authorize_then_capture")
    monkeypatch.setenv("QR_SECRETS", json.dumps({"k1": STRONG_SECRET, "k2": STRONG_SECRET + "2"}))
    monkeypatch.setenv("QR_ACTIVE_KID", "k2")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.is_production
    assert settings.qr_secret_map == {"k1": STRONG_SECRET, "k2": STRONG_SECRET + "2"}
    assert settings.qr_active_kid == "k2"
    assert settings.mock_webhook_secret == STRONG_SECRET
    assert settings.payment_policy == "authorize_then_capture"
    assert not settings.mock_gateway_enabled  # never in production (spec 11.2)
    assert settings.database_url.endswith("@db:5432/x")
    assert settings.redis_url == ""
    assert settings.jwt_secret == STRONG_SECRET
    assert settings.jwt_access_minutes == 5
    assert settings.field_encryption_keys == [FIELD_KEY]
    assert str(settings.storage_dir) == "/srv/media"


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError, match="log_level"):
        Settings(_env_file=None)  # type: ignore[call-arg]


# ---------- every secret is required, in every environment (D89) ----------


@pytest.mark.parametrize("missing", ["unset", "empty"])
@pytest.mark.parametrize("name", SECRET_NAMES)
@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_every_secret_is_required_in_every_environment_D89(
    monkeypatch: pytest.MonkeyPatch, environment: str, name: str, missing: str
) -> None:
    _set_valid_secrets(monkeypatch, environment)
    Settings(_env_file=None)  # type: ignore[call-arg]  # the valid set is accepted
    if missing == "unset":
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, "")
    with pytest.raises(ValidationError, match=f"{name} is required"):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize("weak", ["short", "change-me" * 5], ids=["short", "placeholder"])
@pytest.mark.parametrize("name", ["JWT_SECRET", "MOCK_WEBHOOK_SECRET", "QR_SECRETS"])
@pytest.mark.parametrize("environment", ENVIRONMENTS)
def test_short_or_placeholder_secrets_are_refused_in_every_environment_D89(
    monkeypatch: pytest.MonkeyPatch, environment: str, name: str, weak: str
) -> None:
    _set_valid_secrets(monkeypatch, environment)
    monkeypatch.setenv(name, json.dumps({"k1": weak}) if name == "QR_SECRETS" else weak)
    with pytest.raises(ValidationError, match=name):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JWT_SECRET", TEST_JWT_SECRET),
        ("FIELD_ENCRYPTION_KEY", TEST_FIELD_ENCRYPTION_KEY),
        ("MOCK_WEBHOOK_SECRET", TEST_MOCK_WEBHOOK_SECRET),
        ("QR_SECRETS", json.dumps({"k1": TEST_QR_SECRET})),
    ],
)
def test_the_test_only_secrets_work_in_tests_and_are_refused_in_production_D89(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    _set_valid_secrets(monkeypatch, "test")
    monkeypatch.setenv(name, value)
    Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setenv("ENV", "production")
    with pytest.raises(ValidationError, match=f"{name}.* test-only value"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_the_test_only_fingerprints_match_the_test_values_D89() -> None:
    """config.py lists the test-only values by SHA-256 only; this keeps the two in step."""
    expected = {hashlib.sha256(value.encode()).hexdigest() for value in TEST_ONLY_VALUES}
    listed = config._TEST_ONLY_SHA256
    assert listed == expected


@pytest.mark.parametrize("environment", ENVIRONMENTS)
@pytest.mark.parametrize("name", SECRET_NAMES)
def test_a_retired_development_value_is_refused_in_every_environment_D89(
    monkeypatch: pytest.MonkeyPatch, environment: str, name: str
) -> None:
    """The four values built in until Gate 9c are public in the Git history; config.py keeps
    only their fingerprints, so this checks the mechanism with a stand-in value: accepted, then
    refused once its fingerprint is listed."""
    if name == "FIELD_ENCRYPTION_KEY":
        retired = Fernet.generate_key().decode()
        value = f"{FIELD_KEY},{retired}"  # as the older key of a rotation
    else:
        retired = "a-stand-in-for-a-retired-value-0123"
        value = json.dumps({"k1": retired}) if name == "QR_SECRETS" else retired
    _set_valid_secrets(monkeypatch, environment)
    monkeypatch.setenv(name, value)
    Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setattr(
        config, "_RETIRED_DEVELOPMENT_SHA256", {hashlib.sha256(retired.encode()).hexdigest()}
    )
    with pytest.raises(ValidationError, match=f"{name}.* retired development value"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_the_retired_list_holds_four_fingerprints_and_no_test_value_D89() -> None:
    assert len(config._RETIRED_DEVELOPMENT_SHA256) == 4
    assert all(
        re.fullmatch(r"[0-9a-f]{64}", digest) for digest in config._RETIRED_DEVELOPMENT_SHA256
    )
    assert not config._RETIRED_DEVELOPMENT_SHA256 & config._TEST_ONLY_SHA256


def test_a_refused_setting_is_named_but_no_value_is_echoed_D89(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    markers = {
        "JWT_SECRET": "marker-jwt-" + "j" * 30,
        "MOCK_WEBHOOK_SECRET": "marker-webhook-" + "w" * 30,
        "QR_SECRETS": json.dumps({"k1": "marker-qr-" + "q" * 30}),
    }
    for name, value in markers.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("FIELD_ENCRYPTION_KEY", "")
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None, mock_webhook_secret=markers["MOCK_WEBHOOK_SECRET"])  # type: ignore[call-arg]
    message = str(refused.value)
    assert "FIELD_ENCRYPTION_KEY is required" in message
    assert "marker" not in message
    assert "jjjj" not in message and "wwww" not in message and "qqqq" not in message
    assert "input_value" not in message


# ---------- production rules kept from earlier gates ----------


@pytest.mark.parametrize(
    "secret",
    ["", "short", "change-me" * 5, TEST_JWT_SECRET],
    ids=["empty", "short", "placeholder", "test-only"],
)
def test_production_refuses_a_weak_jwt_secret(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    _set_valid_secrets(monkeypatch, "production")
    monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "secret",
    ["", "short", "change-me" * 5, TEST_MOCK_WEBHOOK_SECRET],
    ids=["empty", "short", "placeholder", "test-only"],
)
def test_production_refuses_a_weak_webhook_secret_PAY_R1(
    monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    _set_valid_secrets(monkeypatch, "production")
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", secret)
    with pytest.raises(ValidationError, match="MOCK_WEBHOOK_SECRET"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_development_enables_the_mock_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_valid_secrets(monkeypatch, "development")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.payment_policy == "capture_on_success"  # spec 8.6 BOOK-R4 default
    assert settings.mock_gateway_enabled


@pytest.mark.parametrize(
    ("secrets", "active"),
    [
        ("", "k1"),
        (json.dumps({"k1": "short"}), "k1"),
        (json.dumps({"k1": "change-me" * 5}), "k1"),
        (json.dumps({"k1": TEST_QR_SECRET}), "k1"),
        (json.dumps({"k1": STRONG_SECRET}), "k2"),
        (json.dumps({"bad kid!": STRONG_SECRET}), "bad kid!"),
        ("not json", "k1"),
        (json.dumps(["k1", STRONG_SECRET]), "k1"),
    ],
    ids=[
        "empty",
        "short",
        "placeholder",
        "test-only",
        "active-kid-missing",
        "bad-kid",
        "not-json",
        "not-an-object",
    ],
)
def test_production_refuses_weak_or_malformed_qr_secrets_QR_R3(
    monkeypatch: pytest.MonkeyPatch, secrets: str, active: str
) -> None:
    _set_valid_secrets(monkeypatch, "production")
    monkeypatch.setenv("QR_SECRETS", secrets)
    monkeypatch.setenv("QR_ACTIVE_KID", active)
    with pytest.raises(ValidationError, match="QR_SECRETS"):
        Settings(_env_file=None)  # type: ignore[call-arg]


# ---------- the example file ----------


def test_example_env_file_has_no_comment_after_an_empty_value_D80() -> None:
    """Docker Compose reads `KEY=   # note` as the value "# note"; pydantic-settings reads it as
    empty. Found at Gate 8b: METRICS_TOKEN became the comment and Prometheus got 401."""
    bad = [
        line for line in EXAMPLE_ENV.read_text().splitlines() if re.match(r"^[A-Z0-9_]+=\s+#", line)
    ]
    assert bad == []


def test_example_env_file_leaves_every_secret_empty_D89() -> None:
    """No secret in a tracked file: `make env` fills these in the developer's own .env."""
    values = dict(
        line.split("=", 1)
        for line in EXAMPLE_ENV.read_text().splitlines()
        if re.match(r"^[A-Z0-9_]+=", line)
    )
    assert {name: values[name] for name in SECRET_NAMES} == dict.fromkeys(SECRET_NAMES, "")


# ---------- A demo deployment (D91) ----------


def test_production_demo_payments_switch_turns_on_only_the_mock_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_valid_secrets(monkeypatch, "production")
    assert not Settings(_env_file=None).mock_gateway_enabled  # type: ignore[call-arg]
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.is_production
    assert settings.mock_gateway_enabled


def test_production_still_refuses_weak_secrets_with_demo_payments_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_valid_secrets(monkeypatch, "production")
    monkeypatch.setenv("DEMO_PAYMENTS", "true")
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(_env_file=None)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "given",
    [
        "postgres://u:p@host:5432/db",
        "postgresql://u:p@host:5432/db",
        "postgresql+psycopg://u:p@host:5432/db",
    ],
)
def test_database_url_from_a_host_gets_the_psycopg_driver(
    monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    _set_valid_secrets(monkeypatch, "production")
    monkeypatch.setenv("DATABASE_URL", given)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.database_url == "postgresql+psycopg://u:p@host:5432/db"


def test_vercel_sends_the_same_page_headers_as_the_api() -> None:
    """vercel.json repeats the site's CSP and headers for the pages Vercel serves itself."""
    from app.core.security_headers import _COMMON_HEADERS, SITE_CSP

    root = Path(__file__).resolve().parents[2]
    vercel = json.loads((root / "vercel.json").read_text())
    (rule,) = vercel["headers"]
    headers = {item["key"]: item["value"] for item in rule["headers"]}
    assert headers["Content-Security-Policy"] == SITE_CSP
    for name, value in _COMMON_HEADERS.items():
        assert headers[name] == value
    assert headers["Cache-Control"] == "no-cache"  # D81
    assert rule["source"] == "/((?!api/|media/).*)"  # API answers keep their own headers
