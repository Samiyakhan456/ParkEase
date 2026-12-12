"""Fixed, test-only values for the four required secrets (DECISIONS D89).

There are no built-in development secrets: every Settings() needs JWT_SECRET,
FIELD_ENCRYPTION_KEY, MOCK_WEBHOOK_SECRET and QR_SECRETS. `tests/conftest.py` imports this
module before anything imports the app (app/main.py builds the app at import time), and
importing it puts these values into os.environ, overriding any secret in the developer's shell
or .env. Code that reads the environment then sees them too: `get_settings()` in the CLI tests
and the worker started as a separate process.

The values are readable, obviously fake and public, so they are built here rather than written
out as random-looking strings, and production refuses each of them (`app/core/config.py`,
checked by `tests/unit/test_config.py`).
"""

import base64
import json
import os


def _test_only_value(name: str) -> str:
    """Long enough for the settings' 32-character rule; never valid in production."""
    return f"parkease-test-only-{name}-value".ljust(48, "-")


TEST_JWT_SECRET = _test_only_value("jwt")
TEST_MOCK_WEBHOOK_SECRET = _test_only_value("webhook")
TEST_QR_SECRET = _test_only_value("qr")
TEST_QR_ACTIVE_KID = "k1"
# A Fernet key is 32 bytes in URL-safe base64: these 32 bytes are a plain sentence.
TEST_FIELD_ENCRYPTION_KEY = base64.urlsafe_b64encode(b"ParkEase tests only, not secret.").decode()

TEST_ENVIRONMENT = {
    "JWT_SECRET": TEST_JWT_SECRET,
    "FIELD_ENCRYPTION_KEY": TEST_FIELD_ENCRYPTION_KEY,
    "MOCK_WEBHOOK_SECRET": TEST_MOCK_WEBHOOK_SECRET,
    "QR_SECRETS": json.dumps({TEST_QR_ACTIVE_KID: TEST_QR_SECRET}),
    "QR_ACTIVE_KID": TEST_QR_ACTIVE_KID,
}

# Every value production refuses as test-only (one per secret; the QR map's secret, not the
# JSON around it).
TEST_ONLY_VALUES = (
    TEST_JWT_SECRET,
    TEST_FIELD_ENCRYPTION_KEY,
    TEST_MOCK_WEBHOOK_SECRET,
    TEST_QR_SECRET,
)

os.environ.update(TEST_ENVIRONMENT)
