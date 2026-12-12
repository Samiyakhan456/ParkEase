"""Field encryption, file storage and upload validation (spec 16.3, 18 item 12)."""

import io
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from PIL import Image
from pydantic import ValidationError

from app.core import uploads
from app.core.config import Settings
from app.core.crypto import FieldCipher, mask
from app.core.errors import AppError
from app.core.storage import LocalStorage, random_key
from tests.factories import image_bytes, pdf_bytes
from tests.fixed_secrets import TEST_FIELD_ENCRYPTION_KEY

# ---------- field encryption ----------


def test_cipher_round_trip_and_ciphertext_hides_value() -> None:
    cipher = FieldCipher([Fernet.generate_key().decode()])
    token = cipher.encrypt("ABCDE1234F")
    assert b"ABCDE1234F" not in token
    assert cipher.decrypt(token) == "ABCDE1234F"
    assert cipher.encrypt("ABCDE1234F") != token  # random IV each time


def test_cipher_key_rotation_reads_old_rows_and_rewrites_with_new_key() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = FieldCipher([old]).encrypt("50100012345678")
    rotated_cipher = FieldCipher([new, old])
    assert rotated_cipher.decrypt(token) == "50100012345678"
    rotated = rotated_cipher.rotate(token)
    assert FieldCipher([new]).decrypt(rotated) == "50100012345678"


def test_cipher_with_wrong_key_fails_closed() -> None:
    token = FieldCipher([Fernet.generate_key().decode()]).encrypt("secret")
    with pytest.raises(AppError) as error:
        FieldCipher([Fernet.generate_key().decode()]).decrypt(token)
    assert error.value.status_code == 500


def test_cipher_needs_a_key() -> None:
    with pytest.raises(ValueError):
        FieldCipher([])


def test_mask_shows_last_four_only() -> None:
    assert mask("50100012345678") == "XXXX5678"
    assert mask("1234") == "XXXX"
    assert mask("") == "XXXX"


@pytest.mark.parametrize("env", ["development", "test"])
def test_settings_have_no_default_key_outside_production_D89(env: str) -> None:
    """No built-in key: an empty one is refused, not replaced (spec 16.3, DECISIONS D89)."""
    with pytest.raises(ValidationError, match="FIELD_ENCRYPTION_KEY is required"):
        Settings(_env_file=None, env=env, field_encryption_key="")  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="FIELD_ENCRYPTION_KEY is required"):
        Settings(_env_file=None, env=env, field_encryption_key=" , ")  # type: ignore[call-arg]


def test_settings_accept_comma_separated_keys() -> None:
    keys = [Fernet.generate_key().decode(), Fernet.generate_key().decode()]
    settings = Settings(_env_file=None, env="test", field_encryption_key=" , ".join(keys))  # type: ignore[call-arg]
    assert settings.field_encryption_keys == keys


@pytest.mark.parametrize("key", ["change-me", "c2hvcnQ=", "not base64 !!"])
def test_settings_reject_invalid_keys(key: str) -> None:
    with pytest.raises(ValidationError, match="FIELD_ENCRYPTION_KEY"):
        Settings(_env_file=None, env="test", field_encryption_key=key)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "key",
    [
        "",
        TEST_FIELD_ENCRYPTION_KEY,
        f"{Fernet.generate_key().decode()},{TEST_FIELD_ENCRYPTION_KEY}",
    ],
    ids=["empty", "test-only", "test-only-in-a-rotation"],
)
def test_production_requires_a_real_key(key: str) -> None:
    with pytest.raises(ValidationError, match="FIELD_ENCRYPTION_KEY"):
        Settings(  # type: ignore[call-arg]
            _env_file=None, env="production", jwt_secret="p" * 40, field_encryption_key=key
        )


# ---------- storage ----------


def test_storage_saves_reads_and_deletes(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    key = random_key("listings", "jpg")
    assert key.startswith("listings/") and key.endswith(".jpg") and len(key) == 9 + 32 + 4
    storage.save(key, b"data")
    assert storage.path(key).read_bytes() == b"data"
    assert not list(storage.path(key).parent.glob(".upload-*"))  # no temporary leftovers
    storage.delete(key)
    assert not storage.path(key).exists()
    storage.delete(key)  # deleting twice is fine


def test_storage_delete_failure_is_logged_not_raised(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    (tmp_path / "listings" / "a.jpg").mkdir(parents=True)  # a directory cannot be unlinked
    storage.delete("listings/a.jpg")
    assert (tmp_path / "listings" / "a.jpg").exists()


def test_random_keys_do_not_repeat() -> None:
    assert len({random_key("x", "png") for _ in range(1000)}) == 1000


@pytest.mark.parametrize("key", ["../outside.txt", "a/../../outside.txt", "/etc/passwd", "", "."])
def test_storage_refuses_keys_outside_its_root(tmp_path: Path, key: str) -> None:
    storage = LocalStorage(tmp_path / "root")
    with pytest.raises(ValueError):
        storage.path(key)


def test_storage_write_failure_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(tmp_path)

    def broken_replace(source: str, target: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("app.core.storage.os.replace", broken_replace)
    with pytest.raises(OSError):
        storage.save("docs/a.pdf", b"data")
    assert list((tmp_path / "docs").iterdir()) == []


# ---------- uploads (type from content, size caps, clean photos) ----------


@pytest.mark.parametrize(
    ("data", "content_type"),
    [
        (image_bytes("JPEG"), "image/jpeg"),
        (image_bytes("PNG"), "image/png"),
        (image_bytes("WEBP"), "image/webp"),
        (pdf_bytes(), "application/pdf"),
        (b"GIF89a....", None),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", None),
        (b"", None),
    ],
)
def test_sniff_reads_the_type_from_the_bytes(data: bytes, content_type: str | None) -> None:
    kind = uploads.sniff(data)
    assert (kind.content_type if kind else None) == content_type


def test_read_limited_rejects_one_byte_too_many() -> None:
    assert uploads.read_limited(io.BytesIO(b"x" * 10), 10) == b"x" * 10
    with pytest.raises(AppError) as error:
        uploads.read_limited(io.BytesIO(b"x" * 11), 10)
    assert (error.value.status_code, error.value.code) == (413, "PAYLOAD_TOO_LARGE")


def _exif_with_gps_and_rotation() -> Image.Exif:
    exif = Image.Exif()
    exif[0x0112] = 6  # orientation: rotate 90 degrees to display
    exif[0x010F] = "PrivateCameraMaker"
    exif[0x8825] = {1: "N", 2: (19.0, 3.0, 25.0), 3: "E", 4: (72.0, 50.0, 26.0)}
    return exif


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_clean_photo_drops_metadata_and_keeps_orientation(fmt: str) -> None:
    original = image_bytes(fmt, (60, 30), _exif_with_gps_and_rotation())
    assert b"PrivateCameraMaker" in original

    clean = uploads.clean_photo(original)

    assert b"PrivateCameraMaker" not in clean.data
    reopened = Image.open(io.BytesIO(clean.data))
    assert dict(reopened.getexif()) == {}
    assert reopened.size == (30, 60)  # the rotation was applied before EXIF was dropped
    assert reopened.format == fmt


def test_clean_photo_converts_cmyk_jpeg_to_rgb() -> None:
    buffer = io.BytesIO()
    Image.new("CMYK", (10, 10), (0, 50, 100, 0)).save(buffer, "JPEG")
    clean = uploads.clean_photo(buffer.getvalue())
    assert Image.open(io.BytesIO(clean.data)).mode == "RGB"


def test_clean_photo_caps_the_long_edge() -> None:
    clean = uploads.clean_photo(image_bytes("PNG", (4000, 1000)))
    assert Image.open(io.BytesIO(clean.data)).size == (uploads.PHOTO_MAX_EDGE, 640)


def test_clean_photo_keeps_palette_transparency() -> None:
    buffer = io.BytesIO()
    Image.new("P", (8, 8)).save(buffer, "PNG", transparency=0)
    clean = uploads.clean_photo(buffer.getvalue())
    assert Image.open(io.BytesIO(clean.data)).mode == "RGBA"


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xd8\xff" + b"not really a jpeg" * 10,  # right magic bytes, broken body
        image_bytes("JPEG")[:200],  # truncated
        b"%PDF-1.4 pretending to be a photo %%EOF",
        b"#!/bin/sh\necho hello\n",
    ],
)
def test_clean_photo_rejects_files_that_are_not_real_images(data: bytes) -> None:
    with pytest.raises(AppError) as error:
        uploads.clean_photo(data)
    assert (error.value.status_code, error.value.code) == (415, "UNSUPPORTED_FILE_TYPE")


def test_clean_photo_rejects_decompression_bombs() -> None:
    buffer = io.BytesIO()
    Image.new("1", (7000, 7000)).save(buffer, "PNG")  # 49 megapixels in a few kilobytes
    assert len(buffer.getvalue()) < 100_000
    with pytest.raises(AppError, match="too many pixels"):
        uploads.clean_photo(buffer.getvalue())


def test_clean_photo_rejects_empty_and_oversized_files() -> None:
    with pytest.raises(AppError) as empty:
        uploads.clean_photo(b"")
    assert empty.value.status_code == 422
    with pytest.raises(AppError) as large:
        uploads.clean_photo(b"\xff\xd8\xff" + b"0" * uploads.PHOTO_MAX_BYTES)
    assert large.value.status_code == 413


def test_check_document_keeps_bytes_and_accepts_pdf_jpeg_png() -> None:
    for data in (pdf_bytes(), image_bytes("JPEG"), image_bytes("PNG")):
        assert uploads.check_document(data).data == data


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.4\n" + b"0" * 4096,  # no end-of-file marker: truncated
        image_bytes("WEBP"),  # not a document type
        b"\x89PNG\r\n\x1a\n broken",
    ],
)
def test_check_document_rejects_bad_files(data: bytes) -> None:
    with pytest.raises(AppError) as error:
        uploads.check_document(data)
    assert error.value.code == "UNSUPPORTED_FILE_TYPE"
