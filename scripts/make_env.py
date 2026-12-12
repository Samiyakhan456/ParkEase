"""`make env`: create .env and fill in the required secrets that are missing (DECISIONS D89).

* Without a .env, copies .env.example to .env first.
* Generates each of JWT_SECRET, FIELD_ENCRYPTION_KEY, MOCK_WEBHOOK_SECRET and QR_SECRETS
  only when it is missing or empty. A value that is already set is never changed, so running
  this again changes nothing.
* Leaves every other line as it is, writes the file in one step (a new file, then a rename)
  and makes it readable and writable by its owner only (0600).
* Prints setting names and what it did, never a value.

Each secret gets the format the application expects (`app/core/config.py`):

* JWT_SECRET and MOCK_WEBHOOK_SECRET: HMAC-SHA256 keys, plain strings; 64 URL-safe characters
  (48 random bytes).
* FIELD_ENCRYPTION_KEY: a Fernet key, 32 random bytes in URL-safe base64 (44 characters).
* QR_SECRETS: JSON mapping key ids to HMAC-SHA256 secrets; one secret under QR_ACTIVE_KID (or
  "k1" when that is empty), written in single quotes so Docker Compose and pydantic-settings
  both read the JSON literally.

Standard library only, and Python 3.9 or later, so it runs before any virtualenv or image
exists (the python3 that comes with the Xcode command line tools is enough).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QR_KID = "k1"
QR_KID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,16}$")  # as in app/core/config.py
OWNER_ONLY = 0o600


def _token() -> str:
    return secrets.token_urlsafe(48)


def _fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def _qr_secrets(kid: str) -> str:
    return "'" + json.dumps({kid: _token()}, separators=(",", ":")) + "'"


class EnvError(Exception):
    """A problem that stops `make env` before anything is written."""


def _assignment(name: str) -> re.Pattern[str]:
    return re.compile(r"^\s*(?:export\s+)?" + re.escape(name) + r"\s*=(.*)$")


def _find(lines: list[str], name: str) -> tuple[int, str] | None:
    """The line that sets `name` and its raw value; the last one wins, as in both .env readers
    (Docker Compose and pydantic-settings)."""
    pattern = _assignment(name)
    found = None
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if match:
            found = (index, match.group(1))
    return found


def _is_empty(raw: str) -> bool:
    """Empty, empty quotes, or only a comment after a space, which the app reads as empty and
    Docker Compose would read as the value (DECISIONS D80). `KEY=#abc` is a value to both, so
    it is kept."""
    return raw.strip() in ("", "''", '""') or re.match(r"\s+#", raw) is not None


def _value(lines: list[str], name: str) -> str:
    found = _find(lines, name)
    if found is None or _is_empty(found[1]):
        return ""
    value = found[1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value.split(" #", 1)[0].strip()


def _generators(lines: list[str]) -> dict[str, Callable[[], str]]:
    kid = _value(lines, "QR_ACTIVE_KID") or DEFAULT_QR_KID
    if not QR_KID_PATTERN.match(kid):
        raise EnvError(
            "QR_ACTIVE_KID in .env must be 1-16 letters, digits, _ or -; fix it and run again"
        )
    return {
        "JWT_SECRET": _token,
        "FIELD_ENCRYPTION_KEY": _fernet_key,
        "MOCK_WEBHOOK_SECRET": _token,
        "QR_SECRETS": lambda: _qr_secrets(kid),
    }


def _write_owner_only(path: Path, text: str) -> None:
    """Write through a new 0600 file in the same folder, then rename it over `path`, so the
    secrets are never readable by others, not even for a moment."""
    descriptor, temporary = tempfile.mkstemp(prefix=".env.", dir=path.parent)
    try:
        os.fchmod(descriptor, OWNER_ONLY)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def make_env(env_path: Path, example_path: Path) -> list[str]:
    """Create or complete `env_path`; returns what was done, one line per step, no values."""
    report: list[str] = []
    if env_path.exists():
        text = env_path.read_text(encoding="utf-8")
    else:
        if not example_path.exists():
            raise EnvError(f"{example_path.name} not found: run this from the project folder")
        text = example_path.read_text(encoding="utf-8")
        report.append(f"{env_path.name}: created from {example_path.name}")

    lines = text.splitlines()
    generated = False
    for name, generate in _generators(lines).items():
        found = _find(lines, name)
        if found is not None and not _is_empty(found[1]):
            report.append(f"{name}: kept (already set)")
            continue
        line = f"{name}={generate()}"
        if found is None:
            lines.append(line)
        else:
            lines[found[0]] = line
        generated = True
        report.append(f"{name}: generated")

    if generated or not env_path.exists():
        _write_owner_only(env_path, "\n".join(lines) + "\n")
    elif env_path.stat().st_mode & 0o777 != OWNER_ONLY:
        os.chmod(env_path, OWNER_ONLY)
    report.append(f"{env_path.name}: readable and writable by its owner only (600)")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--example", type=Path, default=ROOT / ".env.example")
    args = parser.parse_args(argv)
    try:
        for line in make_env(args.env_file, args.example):
            print(line)
    except EnvError as error:
        print(f"make env: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
