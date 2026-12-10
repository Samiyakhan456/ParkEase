"""Upload validation (spec 2.3, 16.3): the type comes from the file's own bytes (never from its
name or the client's Content-Type), sizes are capped, and images must decode.

Listing photos are re-encoded with Pillow: orientation applied, metadata (EXIF GPS position,
camera, time) dropped, long edge capped at 2560 px (DECISIONS D20). Verification documents are
validated but kept byte-for-byte, so admins review exactly what the host uploaded.
"""

from dataclasses import dataclass
from io import BytesIO
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import AppError

MIB = 1024 * 1024
PHOTO_MAX_BYTES = 5 * MIB
DOCUMENT_MAX_BYTES = 8 * MIB
# Decoding a small file into a huge bitmap (a "decompression bomb") is refused.
MAX_IMAGE_PIXELS = 40_000_000
PHOTO_MAX_EDGE = 2560


@dataclass(frozen=True)
class FileKind:
    content_type: str
    extension: str
    pillow_format: str  # images only; PDFs are never decoded


JPEG = FileKind("image/jpeg", "jpg", "JPEG")
PNG = FileKind("image/png", "png", "PNG")
WEBP = FileKind("image/webp", "webp", "WEBP")
PDF = FileKind("application/pdf", "pdf", "PDF")

PHOTO_KINDS = (JPEG, PNG, WEBP)
DOCUMENT_KINDS = (JPEG, PNG, PDF)


@dataclass(frozen=True)
class CleanFile:
    data: bytes
    kind: FileKind


def sniff(data: bytes) -> FileKind | None:
    """The file type from its leading bytes ("magic numbers")."""
    if data.startswith(b"\xff\xd8\xff"):
        return JPEG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return WEBP
    if data.startswith(b"%PDF-"):
        return PDF
    return None


def too_large(max_bytes: int) -> AppError:
    return AppError(
        "PAYLOAD_TOO_LARGE",
        f"The file is too large. The limit is {max_bytes // MIB} MB.",
        413,
        {"max_bytes": max_bytes},
    )


def _unsupported(allowed: tuple[FileKind, ...], message: str | None = None) -> AppError:
    names = ", ".join(kind.extension.upper() for kind in allowed)
    return AppError(
        "UNSUPPORTED_FILE_TYPE",
        message or f"This type of file is not accepted. Use {names}.",
        415,
        {"allowed": [kind.content_type for kind in allowed]},
    )


def read_limited(stream: BinaryIO, max_bytes: int) -> bytes:
    """Read at most `max_bytes`; one byte more means the file is too large."""
    data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise too_large(max_bytes)
    return data


def _check(data: bytes, allowed: tuple[FileKind, ...], max_bytes: int) -> FileKind:
    if not data:
        raise AppError("VALIDATION_ERROR", "The file is empty.", 422)
    if len(data) > max_bytes:
        raise too_large(max_bytes)
    kind = sniff(data)
    if kind is None or kind not in allowed:
        raise _unsupported(allowed)
    return kind


def _decode(data: bytes, kind: FileKind, allowed: tuple[FileKind, ...]) -> Image.Image:
    invalid = _unsupported(allowed, "The file is damaged or is not a real image.")
    try:
        image = Image.open(BytesIO(data), formats=[kind.pillow_format])
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise _unsupported(allowed, "The image has too many pixels.")
        image.load()
    except AppError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise invalid from exc
    return image


def clean_photo(data: bytes) -> CleanFile:
    """Validate a listing photo and re-encode it without metadata."""
    kind = _check(data, PHOTO_KINDS, PHOTO_MAX_BYTES)
    image = _decode(data, kind, PHOTO_KINDS)
    image = ImageOps.exif_transpose(image)  # keep the visible orientation once EXIF is gone
    if image.mode in ("P", "PA"):
        image = image.convert("RGBA")  # keeps palette transparency without the palette
    image.thumbnail((PHOTO_MAX_EDGE, PHOTO_MAX_EDGE))
    # A new image holds pixels only: no EXIF, XMP, ICC or text chunks carry over.
    clean = Image.new(image.mode, image.size)
    clean.paste(image)
    output = BytesIO()
    if kind is JPEG:
        if clean.mode not in ("RGB", "L"):
            clean = clean.convert("RGB")
        clean.save(output, format="JPEG", quality=85, optimize=True)
    elif kind is PNG:
        clean.save(output, format="PNG", optimize=True)
    else:
        clean.save(output, format="WEBP", quality=85)
    return CleanFile(output.getvalue(), kind)


def check_document(data: bytes) -> CleanFile:
    """Validate a verification document (stored as uploaded)."""
    kind = _check(data, DOCUMENT_KINDS, DOCUMENT_MAX_BYTES)
    if kind is PDF:
        if b"%%EOF" not in data[-2048:]:
            raise _unsupported(DOCUMENT_KINDS, "The PDF is damaged or incomplete.")
    else:
        _decode(data, kind, DOCUMENT_KINDS)
    return CleanFile(data, kind)
