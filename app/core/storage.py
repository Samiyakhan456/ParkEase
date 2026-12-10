"""File storage for uploads (spec 2.3, HOST-R2).

Two roots: a public one served at /media (listing photos) and a private one that is never
mounted (verification documents, served only through authorised endpoints). Keys are relative
paths that the application generates itself (random names); `path()` still refuses anything
that would resolve outside the root.

Local disk is the only backend; the interface leaves room for object storage later.
"""

import os
import secrets
import tempfile
from pathlib import Path
from typing import Protocol

from app.core.logging import get_logger

log = get_logger("app.storage")


class FileStorage(Protocol):
    def save(self, key: str, data: bytes) -> None: ...
    def path(self, key: str) -> Path: ...
    def delete(self, key: str) -> None: ...


def random_key(folder: str, extension: str) -> str:
    """A new unguessable key such as `listings/3f9c...e1.jpg` (128 random bits)."""
    return f"{folder}/{secrets.token_hex(16)}.{extension}"


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def path(self, key: str) -> Path:
        candidate = (self.root / key).resolve()
        if not candidate.is_relative_to(self.root) or candidate == self.root:
            raise ValueError("storage key escapes the storage root")
        return candidate

    def save(self, key: str, data: bytes) -> None:
        """Write atomically: a reader never sees a half-written file."""
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
            os.chmod(temporary, 0o640)
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def delete(self, key: str) -> None:
        """Best effort: a file left behind is logged, never an error for the caller."""
        try:
            self.path(key).unlink(missing_ok=True)
        except OSError:
            log.warning("storage.delete_failed", key=key)
