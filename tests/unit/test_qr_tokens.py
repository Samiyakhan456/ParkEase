"""QR pass tokens (spec 12.1): HMAC-SHA256 over the encoded payload (QR-R3), and anything
altered, forged or malformed is refused (QR-R4)."""

import base64
import hashlib
import hmac
import json
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.modules.access import tokens
from app.modules.access.tokens import Claims, InvalidToken

SECRETS = {"k1": "first-secret-" * 3, "k2": "second-secret-" * 3}
CLAIMS = Claims(
    booking_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
    token_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
    valid_from=1_765_000_000,
    valid_until=1_765_100_000,
    kid="k1",
)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_a_token_has_the_spec_format_and_verifies_QR_R3() -> None:
    token = tokens.sign(CLAIMS, SECRETS["k1"])
    encoded, signature = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    assert payload == {
        "v": 1,
        "bid": str(CLAIMS.booking_id),
        "tid": str(CLAIMS.token_id),
        "vf": CLAIMS.valid_from,
        "vu": CLAIMS.valid_until,
        "kid": "k1",
    }
    expected = hmac.new(SECRETS["k1"].encode(), encoded.encode(), hashlib.sha256).digest()
    assert signature == _b64(expected)
    assert "=" not in token
    assert tokens.verify(token, SECRETS) == CLAIMS


def test_each_key_verifies_its_own_tokens_during_a_rotation() -> None:
    newer = Claims(**{**CLAIMS.__dict__, "kid": "k2"})
    assert tokens.verify(tokens.sign(newer, SECRETS["k2"]), SECRETS) == newer
    assert tokens.verify(tokens.sign(CLAIMS, SECRETS["k1"]), SECRETS) == CLAIMS
    with pytest.raises(InvalidToken):  # k1 removed: its tokens stop working
        tokens.verify(tokens.sign(CLAIMS, SECRETS["k1"]), {"k2": SECRETS["k2"]})


def _tampered(token: str) -> list[str]:
    encoded, signature = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    longer = _b64(json.dumps({**payload, "vu": payload["vu"] + 86_400}).encode())
    other_booking = _b64(json.dumps({**payload, "bid": str(uuid.uuid4())}).encode())
    other_key = _b64(json.dumps({**payload, "kid": "k2"}).encode())
    forged = tokens.sign(CLAIMS, "a-secret-nobody-has-" * 2)
    return [
        f"{longer}.{signature}",
        f"{other_booking}.{signature}",
        f"{other_key}.{signature}",
        forged,
        f"{encoded}.{signature[:-2]}",
        f"{encoded}.",
        encoded,
        token + ".x",
        "",
        "not a token",
        "@@@.###",
        _b64(b"[1,2,3]") + "." + signature,
        _b64(b"\xff\xfe") + "." + signature,
        "a" * 600 + "." + signature,
    ]


@pytest.mark.parametrize("index", range(14))
def test_altered_forged_and_malformed_tokens_are_refused_QR_R4(index: int) -> None:
    with pytest.raises(InvalidToken):
        tokens.verify(_tampered(tokens.sign(CLAIMS, SECRETS["k1"]))[index], SECRETS)


def test_an_unknown_or_missing_key_id_is_refused_QR_R4() -> None:
    for kid in ("k9", "", None, 1):
        payload = _b64(
            json.dumps({"v": 1, "bid": "x", "tid": "y", "vf": 0, "vu": 1, "kid": kid}).encode()
        )
        signature = _b64(hmac.new(b"k", payload.encode(), hashlib.sha256).digest())
        with pytest.raises(InvalidToken):
            tokens.verify(f"{payload}.{signature}", SECRETS)


def test_genuine_tokens_with_bad_claims_are_refused() -> None:
    """Signed with a real key but not a pass we issue: still INVALID_SIGNATURE, never an
    exception the scan endpoint would turn into a 500."""
    for payload in (
        {"v": 2, "bid": str(uuid.uuid4()), "tid": str(uuid.uuid4()), "vf": 0, "vu": 1, "kid": "k1"},
        {"v": 1, "bid": "nope", "tid": str(uuid.uuid4()), "vf": 0, "vu": 1, "kid": "k1"},
        {
            "v": 1,
            "bid": str(uuid.uuid4()),
            "tid": str(uuid.uuid4()),
            "vf": "0",
            "vu": 1,
            "kid": "k1",
        },
        {
            "v": 1,
            "bid": str(uuid.uuid4()),
            "tid": str(uuid.uuid4()),
            "vf": 0,
            "vu": True,
            "kid": "k1",
        },
        {"v": 1, "tid": str(uuid.uuid4()), "vf": 0, "vu": 1, "kid": "k1"},
    ):
        encoded = _b64(json.dumps(payload).encode())
        signature = _b64(
            hmac.new(SECRETS["k1"].encode(), encoded.encode(), hashlib.sha256).digest()
        )
        with pytest.raises(InvalidToken):
            tokens.verify(f"{encoded}.{signature}", SECRETS)


@given(st.text(max_size=700))
def test_arbitrary_text_is_never_accepted_and_never_crashes_QR_R4(text: str) -> None:
    with pytest.raises(InvalidToken):
        tokens.verify(text, SECRETS)


@given(st.integers(min_value=0, max_value=200), st.characters(codec="ascii"))
def test_changing_any_one_character_of_a_token_breaks_it_QR_R4(position: int, char: str) -> None:
    token = tokens.sign(CLAIMS, SECRETS["k1"])
    position %= len(token)
    if token[position] == char:
        return
    changed = token[:position] + char + token[position + 1 :]
    try:
        claims = tokens.verify(changed, SECRETS)
    except InvalidToken:
        return
    # base64 can spell the same bytes two ways in its last character; then nothing changed.
    assert claims == CLAIMS
