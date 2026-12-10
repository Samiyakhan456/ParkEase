"""Field encryption for sensitive values (spec 16.3): bank references and identity numbers.

Fernet (AES-128-CBC with HMAC-SHA256) from `cryptography`. Keys come from FIELD_ENCRYPTION_KEY
(comma-separated, newest first): MultiFernet encrypts with the first key and decrypts with any,
so keys can be rotated. Plain values never leave the owning service: API responses carry only
the masked form, and logs carry neither.
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger

log = get_logger("app.crypto")


class FieldCipher:
    def __init__(self, keys: list[str]) -> None:
        if not keys:
            raise ValueError("at least one key is required")
        self._fernet = MultiFernet([Fernet(key.encode()) for key in keys])

    @staticmethod
    def from_settings(settings: Settings) -> "FieldCipher":
        return FieldCipher(settings.field_encryption_keys)

    def encrypt(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode())

    def decrypt(self, token: bytes) -> str:
        try:
            return self._fernet.decrypt(bytes(token)).decode()
        except InvalidToken as exc:
            # A key was removed before every row was re-encrypted with a newer one.
            log.error("crypto.decrypt_failed")
            raise AppError(
                "INTERNAL_ERROR", "Something went wrong on our side. Please try again.", 500
            ) from exc

    def rotate(self, token: bytes) -> bytes:
        """Re-encrypt with the newest key (for a re-keying job)."""
        return self._fernet.rotate(bytes(token))


def mask(value: str, visible: int = 4) -> str:
    """`XXXX1234`: a fixed-width prefix, so the mask does not reveal the value's length."""
    return "XXXX" + value[-visible:] if len(value) > visible else "XXXX"
