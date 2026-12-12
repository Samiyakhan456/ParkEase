"""`make env` (scripts/make_env.py): creates .env, fills in only the secrets that are empty,
keeps everything else, writes the file owner-only and never prints a value (DECISIONS D89)."""

import base64
import json
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import Settings
from scripts.make_env import make_env

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "make_env.py"
SECRET_NAMES = ["JWT_SECRET", "FIELD_ENCRYPTION_KEY", "MOCK_WEBHOOK_SECRET", "QR_SECRETS"]
TOKEN = re.compile(r"^[A-Za-z0-9_-]{64}$")  # 48 random bytes, URL-safe base64


@pytest.fixture
def example(tmp_path: Path) -> Path:
    path = tmp_path / ".env.example"
    shutil.copyfile(ROOT / ".env.example", path)
    return path


@pytest.fixture
def no_secrets_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test secrets are in os.environ (tests/fixed_secrets.py) and would win over .env."""
    for name in [*SECRET_NAMES, "QR_ACTIVE_KID", "ENV"]:
        monkeypatch.delenv(name, raising=False)


def _run(env_file: Path, example: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--env-file", str(env_file), "--example", str(example)],
        capture_output=True,
        text=True,
        check=False,
    )


def _values(env_file: Path) -> dict[str, str]:
    values = {}
    for line in env_file.read_text().splitlines():
        match = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.usefixtures("no_secrets_in_environment")
def test_a_new_env_gets_every_secret_in_its_own_format_and_the_app_accepts_it_D89(
    tmp_path: Path, example: Path
) -> None:
    env_file = tmp_path / ".env"
    result = _run(env_file, example)
    assert result.returncode == 0, result.stderr
    values = _values(env_file)

    assert TOKEN.match(values["JWT_SECRET"])
    assert TOKEN.match(values["MOCK_WEBHOOK_SECRET"])
    assert len(base64.urlsafe_b64decode(values["FIELD_ENCRYPTION_KEY"])) == 32  # a Fernet key
    quoted = values["QR_SECRETS"]
    assert quoted.startswith("'") and quoted.endswith("'")
    qr_secrets = json.loads(quoted[1:-1])
    assert list(qr_secrets) == ["k1"] and TOKEN.match(qr_secrets["k1"])
    assert len(set(values[name] for name in SECRET_NAMES)) == 4

    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.env == "development"
    assert settings.jwt_secret == values["JWT_SECRET"]
    assert settings.qr_secret_map == qr_secrets

    # Every other line is the example's, unchanged.
    example_lines = example.read_text().splitlines()
    env_lines = env_file.read_text().splitlines()
    assert len(env_lines) == len(example_lines)
    changed = [new for old, new in zip(example_lines, env_lines, strict=True) if old != new]
    assert sorted(line.split("=", 1)[0] for line in changed) == sorted(SECRET_NAMES)


def test_no_value_is_printed_and_the_file_is_owner_only_D89(tmp_path: Path, example: Path) -> None:
    env_file = tmp_path / ".env"
    result = _run(env_file, example)
    assert _mode(env_file) == 0o600
    output = result.stdout + result.stderr
    for name in SECRET_NAMES:
        assert f"{name}: generated" in output
        assert _values(env_file)[name].strip("'") not in output
    assert "created from .env.example" in output


def test_a_second_run_changes_nothing_D89(tmp_path: Path, example: Path) -> None:
    env_file = tmp_path / ".env"
    _run(env_file, example)
    first = env_file.read_bytes()
    result = _run(env_file, example)
    assert result.returncode == 0
    assert env_file.read_bytes() == first
    assert all(f"{name}: kept (already set)" in result.stdout for name in SECRET_NAMES)


def test_each_new_env_gets_its_own_random_secrets_D89(tmp_path: Path, example: Path) -> None:
    one, two = tmp_path / "one.env", tmp_path / "two.env"
    _run(one, example)
    _run(two, example)
    for name in SECRET_NAMES:
        assert _values(one)[name] != _values(two)[name]


@pytest.mark.usefixtures("no_secrets_in_environment")
def test_set_values_and_other_lines_are_kept_and_only_empty_secrets_are_filled_D89(
    tmp_path: Path, example: Path
) -> None:
    env_file = tmp_path / ".env"
    kept = "an-existing-secret-that-must-stay-as-it-is"
    env_file.write_text(
        "API_PORT=8001\n"
        f"JWT_SECRET={kept}\n"
        "FIELD_ENCRYPTION_KEY=   # a comment only: Docker Compose would read it as the value\n"
        'MOCK_WEBHOOK_SECRET=""\n'
        "QR_ACTIVE_KID=k7\n"
        "SOMETHING_ELSE=1\n"
    )
    env_file.chmod(0o644)
    report = make_env(env_file, example)

    assert "JWT_SECRET: kept (already set)" in report
    assert "FIELD_ENCRYPTION_KEY: generated" in report
    assert "MOCK_WEBHOOK_SECRET: generated" in report
    assert "QR_SECRETS: generated" in report  # missing from the file: appended
    values = _values(env_file)
    assert values["JWT_SECRET"] == kept
    assert values["API_PORT"] == "8001" and values["SOMETHING_ELSE"] == "1"
    assert list(json.loads(values["QR_SECRETS"].strip("'"))) == ["k7"]  # the active key id
    assert _mode(env_file) == 0o600
    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.qr_active_kid == "k7"


@pytest.mark.usefixtures("no_secrets_in_environment")
def test_a_value_starting_with_a_hash_is_kept_but_a_comment_only_value_is_filled_D89(
    tmp_path: Path, example: Path
) -> None:
    """Both .env readers take `KEY=#abc` as a value; `KEY= # note` is empty to the app (D80)."""
    env_file = tmp_path / ".env"
    starts_with_a_hash = "#a-value-to-both-readers-not-a-comment-0123456789"
    env_file.write_text(f"JWT_SECRET={starts_with_a_hash}\nMOCK_WEBHOOK_SECRET= # a comment only\n")
    report = make_env(env_file, example)
    assert "JWT_SECRET: kept (already set)" in report
    assert "MOCK_WEBHOOK_SECRET: generated" in report
    assert _values(env_file)["JWT_SECRET"] == starts_with_a_hash
    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.jwt_secret == starts_with_a_hash


def test_an_owner_only_mode_is_restored_on_a_file_with_nothing_to_fill_D89(
    tmp_path: Path, example: Path
) -> None:
    env_file = tmp_path / ".env"
    _run(env_file, example)
    before = env_file.read_bytes()
    env_file.chmod(0o644)
    _run(env_file, example)
    assert _mode(env_file) == 0o600
    assert env_file.read_bytes() == before


@pytest.mark.parametrize("kid", ["bad kid!", "x" * 17])
def test_an_invalid_active_key_id_stops_before_anything_is_written_D89(
    tmp_path: Path, example: Path, kid: str
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"QR_ACTIVE_KID={kid}\n")
    result = _run(env_file, example)
    assert result.returncode == 1
    assert "QR_ACTIVE_KID" in result.stderr
    assert env_file.read_text() == f"QR_ACTIVE_KID={kid}\n"


def test_a_missing_example_is_reported(tmp_path: Path) -> None:
    result = _run(tmp_path / ".env", tmp_path / "missing.example")
    assert result.returncode == 1
    assert "not found" in result.stderr
    assert not (tmp_path / ".env").exists()
