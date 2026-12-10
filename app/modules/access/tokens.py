"""QR pass tokens (spec 12.1, QR-R3/R4), as pure functions.

    token = b64url(payload_json) + "." + b64url(HMAC_SHA256(secret[kid], b64url(payload_json)))
    payload_json = {"v":1,"bid":"<booking>","tid":"<credential>","vf":<epoch s>,"vu":<epoch s>,
                    "kid":"k1"}

`b64url` is URL-safe base64 without padding. The signature covers the encoded payload exactly
as sent, so verification never re-serialises JSON. Signatures are compared with
`hmac.compare_digest`. Tokens and secrets are never logged.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass

VERSION = 1
MAX_TOKEN_LENGTH = 512  # a real token is about 250 characters
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")


class InvalidToken(Exception):
    """Malformed, unknown key, or a signature that does not match: INVALID_SIGNATURE."""


@dataclass(frozen=True)
class Claims:
    booking_id: uuid.UUID
    token_id: uuid.UUID
    valid_from: int  # epoch seconds
    valid_until: int
    kid: str


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    if not _B64URL.match(text):
        raise InvalidToken("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise InvalidToken("not base64url") from exc


def _mac(secret: str, encoded_payload: str) -> bytes:
    return hmac.new(secret.encode(), encoded_payload.encode("ascii"), hashlib.sha256).digest()


def sign(claims: Claims, secret: str) -> str:
    payload = json.dumps(
        {
            "v": VERSION,
            "bid": str(claims.booking_id),
            "tid": str(claims.token_id),
            "vf": claims.valid_from,
            "vu": claims.valid_until,
            "kid": claims.kid,
        },
        separators=(",", ":"),
    )
    encoded = _encode(payload.encode())
    return f"{encoded}.{_encode(_mac(secret, encoded))}"


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidToken("not an integer")
    return value


def verify(token: str, secrets: Mapping[str, str]) -> Claims:
    """The claims of a genuine token, or InvalidToken. Expiry is the caller's check (QR-R5),
    so an expired token can still be told apart from a forged one."""
    if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH or token.count(".") != 1:
        raise InvalidToken("malformed")
    encoded, signature = token.split(".")
    try:
        payload = json.loads(_decode(encoded))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidToken("malformed") from exc
    if not isinstance(payload, dict) or payload.get("v") != VERSION:
        raise InvalidToken("malformed")
    kid = payload.get("kid")
    secret = secrets.get(kid) if isinstance(kid, str) else None
    if secret is None:
        raise InvalidToken("unknown key")
    if not hmac.compare_digest(_decode(signature), _mac(secret, encoded)):
        raise InvalidToken("bad signature")
    try:
        return Claims(
            booking_id=uuid.UUID(str(payload["bid"])),
            token_id=uuid.UUID(str(payload["tid"])),
            valid_from=_int(payload["vf"]),
            valid_until=_int(payload["vu"]),
            kid=str(kid),
        )
    except (KeyError, ValueError) as exc:
        raise InvalidToken("malformed") from exc
