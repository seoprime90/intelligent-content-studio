"""Bounded, EXIF-stripping image validation and WebP variant processor (CP-05)."""

from __future__ import annotations

import asyncio
import hashlib
import io
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


class ImageValidationError(ValueError):
    """Raised when uploaded bytes fail magic-byte, format, size, or pixel-bomb checks."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ProcessedImageResult:
    """Validated metadata and EXIF-stripped WebP variants for a canonical asset."""

    mime_type: str
    extension: str
    width: int
    height: int
    sha256_original: str
    web_bytes: bytes
    thumb_bytes: bytes


def sniff_image_mime(data: bytes) -> str:
    """Validate image magic bytes strictly (JPEG, PNG, WebP only; rejects SVG/GIF/others)."""
    if len(data) < 12:
        raise ImageValidationError("invalid_image", "Uploaded file is empty or truncated.")
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ImageValidationError(
        "unsupported_image_format",
        "Only JPEG, PNG, and WebP images are permitted in V1 (SVG and GIF are excluded).",
    )


def validate_image_bytes(
    data: bytes,
    *,
    max_upload_bytes: int,
    max_image_pixels: int,
) -> tuple[str, str, int, int, str]:
    """Validate magic bytes, byte limit, and decoded pixel bounds without keeping EXIF."""
    if not data:
        raise ImageValidationError("empty_file", "Uploaded file must not be empty.")
    if len(data) > max_upload_bytes:
        raise ImageValidationError(
            "file_too_large",
            f"Uploaded file exceeds maximum allowed size of {max_upload_bytes} bytes.",
        )

    mime_type = sniff_image_mime(data)
    sha256_original = hashlib.sha256(data).hexdigest()

    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_image_pixels
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            transposed = ImageOps.exif_transpose(img)
            width, height = transposed.size
            if width <= 0 or height <= 0 or (width * height) > max_image_pixels:
                raise ImageValidationError(
                    "image_too_large",
                    f"Decoded image dimensions exceed {max_image_pixels} pixels.",
                )
    except Image.DecompressionBombError as exc:
        raise ImageValidationError(
            "decompression_bomb",
            f"Image exceeds maximum decoded pixel limit ({max_image_pixels} pixels).",
        ) from exc
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ImageValidationError("invalid_image", f"Corrupted or invalid image: {exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    return mime_type, _MIME_TO_EXT[mime_type], width, height, sha256_original


def process_image_sync(
    data: bytes,
    *,
    max_upload_bytes: int,
    max_image_pixels: int,
    web_max_width: int = 1920,
    thumb_max_size: tuple[int, int] = (400, 400),
) -> ProcessedImageResult:
    """Decode, normalize EXIF orientation, strip metadata/GPS, and encode WebP variants."""
    mime_type, ext, width, height, sha256_original = validate_image_bytes(
        data,
        max_upload_bytes=max_upload_bytes,
        max_image_pixels=max_image_pixels,
    )

    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_image_pixels
    try:
        with Image.open(io.BytesIO(data)) as img:
            normalized = ImageOps.exif_transpose(img)
            target_mode = "RGBA" if normalized.mode in ("RGBA", "LA", "PA") else "RGB"
            converted = normalized.convert(target_mode)
            # Reconstruct a clean Image with pixel data only so all EXIF/GPS/XMP is stripped.
            clean = Image.new(target_mode, converted.size)
            clean.paste(converted)

            web_img = clean.copy()
            if web_img.width > web_max_width:
                ratio = web_max_width / float(web_img.width)
                web_img = web_img.resize(
                    (web_max_width, max(1, int(round(web_img.height * ratio)))),
                    Image.Resampling.LANCZOS,
                )
            web_buf = io.BytesIO()
            web_img.save(web_buf, format="WEBP", quality=85, method=4)

            thumb_img = clean.copy()
            thumb_img.thumbnail(thumb_max_size, Image.Resampling.LANCZOS)
            thumb_buf = io.BytesIO()
            thumb_img.save(thumb_buf, format="WEBP", quality=80, method=4)
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    return ProcessedImageResult(
        mime_type=mime_type,
        extension=ext,
        width=width,
        height=height,
        sha256_original=sha256_original,
        web_bytes=web_buf.getvalue(),
        thumb_bytes=thumb_buf.getvalue(),
    )


async def process_image_bounded(
    data: bytes,
    *,
    semaphore: asyncio.Semaphore,
    max_upload_bytes: int,
    max_image_pixels: int,
) -> ProcessedImageResult:
    """Run CPU-bound Pillow processing under a bounded concurrency semaphore."""
    async with semaphore:
        return await asyncio.to_thread(
            process_image_sync,
            data,
            max_upload_bytes=max_upload_bytes,
            max_image_pixels=max_image_pixels,
        )
