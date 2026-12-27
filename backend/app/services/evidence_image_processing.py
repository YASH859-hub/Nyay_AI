"""Strict image validation, EXIF/GPS stripping, normalization, and thumbnailing via Pillow."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
from pathlib import Path
import unicodedata

from PIL import Image, ImageFile, ImageOps, UnidentifiedImageError

from ..core.config import Settings
from ..services.exceptions import GrievanceApplicationError

ImageFile.LOAD_TRUNCATED_IMAGES = False

ALLOWED_IMAGE_MIMES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/webp"})
_FORMAT_BY_MIME: dict[str, str] = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
_EXT_BY_FORMAT: dict[str, frozenset[str]] = {
    "JPEG": frozenset({".jpg", ".jpeg"}),
    "PNG": frozenset({".png"}),
    "WEBP": frozenset({".webp"}),
}
_MIME_BY_FORMAT: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}


class UnsupportedImageFormatError(GrievanceApplicationError):
    status_code = 415
    error_code = "UNSUPPORTED_IMAGE_FORMAT"


class EvidenceUploadTooLargeError(GrievanceApplicationError):
    status_code = 413
    error_code = "EVIDENCE_UPLOAD_TOO_LARGE"


class InvalidEvidenceImageError(GrievanceApplicationError):
    status_code = 422
    error_code = "INVALID_EVIDENCE_IMAGE"


@dataclass(frozen=True, slots=True)
class ProcessedEvidenceImage:
    """Validated, EXIF-stripped normalized image and thumbnail with SHA-256 digests."""

    source_mime_type: str
    source_size_bytes: int
    source_sha256: str
    mime_type: str
    image_bytes: bytes
    file_size_bytes: int
    width: int
    height: int
    content_sha256: str
    thumbnail_bytes: bytes
    thumbnail_size_bytes: int
    thumbnail_width: int
    thumbnail_height: int
    thumbnail_sha256: str


def normalize_evidence_caption(raw_caption: str | None) -> str | None:
    """Unicode-NFC normalize optional caption and reject HTML tags and control characters."""
    if raw_caption is None:
        return None
    if not isinstance(raw_caption, str):
        raise InvalidEvidenceImageError("caption must be text.")
    normalized = unicodedata.normalize("NFC", raw_caption)
    for ch in normalized:
        cat = unicodedata.category(ch)
        if cat in {"Cc", "Cs"}:
            raise InvalidEvidenceImageError("caption must not contain control characters.")
    if "<" in normalized or ">" in normalized:
        raise InvalidEvidenceImageError("caption must not contain HTML angle brackets.")
    trimmed = normalized.strip()
    if not trimmed:
        return None
    if len(trimmed) > 300:
        raise InvalidEvidenceImageError("caption must be at most 300 characters.")
    return trimmed


def _encode_clean_webp(
    im: Image.Image,
    *,
    max_edge: int,
    max_bytes: int,
) -> tuple[bytes, int, int]:
    working = im
    if max(working.width, working.height) > max_edge:
        scale = max_edge / float(max(working.width, working.height))
        target_w = max(1, int(round(working.width * scale)))
        target_h = max(1, int(round(working.height * scale)))
        working = working.resize((target_w, target_h), Image.Resampling.LANCZOS)

    if working.mode in {"RGBA", "LA"} or (working.mode == "P" and "transparency" in working.info):
        working = working.convert("RGBA")
    elif working.mode != "RGB":
        working = working.convert("RGB")

    # Strip all metadata/info before encoding a fresh WebP buffer.
    clean = Image.frombytes(working.mode, working.size, working.tobytes())

    encoded_bytes = b""
    for quality in (86, 76, 65, 52):
        buf = BytesIO()
        clean.save(buf, format="WEBP", quality=quality, method=4)
        candidate = buf.getvalue()
        if len(candidate) <= max_bytes:
            encoded_bytes = candidate
            break
    else:
        raise EvidenceUploadTooLargeError("Normalized image exceeds maximum allowed storage size.")

    # Re-verify decoded normalized output and confirm zero EXIF/GPS metadata.
    with Image.open(BytesIO(encoded_bytes)) as check:
        check.load()
        if check.format != "WEBP":
            raise InvalidEvidenceImageError("Normalized image failed format validation.")
        if check.getexif():
            raise InvalidEvidenceImageError("Normalized image unexpectedly retained EXIF metadata.")
        if "exif" in check.info or "xmp" in check.info:
            raise InvalidEvidenceImageError("Normalized image retained embedded metadata.")
        return encoded_bytes, check.width, check.height


def process_uploaded_image(
    *,
    raw_bytes: bytes,
    declared_mime_type: str | None,
    original_filename: str | None,
    settings: Settings,
) -> ProcessedEvidenceImage:
    """Validate uploaded bytes strictly, strip EXIF/GPS, resize, and build WebP derivatives."""
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        raise InvalidEvidenceImageError("Uploaded image file is empty.")

    raw = bytes(raw_bytes)
    max_file_bytes = settings.evidence_max_file_bytes
    if len(raw) > max_file_bytes:
        raise EvidenceUploadTooLargeError(
            f"Uploaded image exceeds maximum limit of {max_file_bytes} bytes."
        )

    cleaned_mime = (declared_mime_type or "").split(";", 1)[0].strip().casefold()
    if cleaned_mime not in ALLOWED_IMAGE_MIMES:
        raise UnsupportedImageFormatError(
            "Unsupported media type; only JPEG, PNG, and WEBP images are accepted."
        )

    cleaned_ext = ""
    if original_filename:
        cleaned_ext = Path(original_filename.strip()).suffix.casefold()
        if cleaned_ext and cleaned_ext not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise UnsupportedImageFormatError(
                "Unsupported file extension; only .jpg, .jpeg, .png, and .webp are accepted."
            )

    source_sha256 = hashlib.sha256(raw).hexdigest()
    max_pixels = settings.evidence_max_pixels
    max_dimension = settings.evidence_max_dimension

    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        try:
            with Image.open(BytesIO(raw)) as probe:
                fmt = (probe.format or "").upper()
                if fmt not in {"JPEG", "PNG", "WEBP"}:
                    raise UnsupportedImageFormatError(
                        "Decoded file content is not a supported JPEG, PNG, or WEBP image."
                    )
                if _FORMAT_BY_MIME[cleaned_mime] != fmt:
                    raise InvalidEvidenceImageError(
                        "Declared MIME type does not match actual image format."
                    )
                if cleaned_ext and cleaned_ext not in _EXT_BY_FORMAT[fmt]:
                    raise InvalidEvidenceImageError(
                        "Filename extension does not match actual image format."
                    )
                if getattr(probe, "is_animated", False) or getattr(probe, "n_frames", 1) > 1:
                    raise UnsupportedImageFormatError(
                        "Animated images are not supported for grievance evidence."
                    )
                w, h = probe.size
                if w <= 0 or h <= 0 or w > max_dimension or h > max_dimension:
                    raise InvalidEvidenceImageError(
                        f"Image dimensions must be between 1 and {max_dimension} pixels per side."
                    )
                if w * h > max_pixels:
                    raise InvalidEvidenceImageError(
                        f"Image pixel count exceeds maximum {max_pixels} pixels."
                    )
                probe.verify()

            with Image.open(BytesIO(raw)) as img:
                img.load()
                if getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) > 1:
                    raise UnsupportedImageFormatError(
                        "Animated images are not supported for grievance evidence."
                    )
                transposed = ImageOps.exif_transpose(img)
                if transposed.width > max_dimension or transposed.height > max_dimension:
                    raise InvalidEvidenceImageError(
                        f"Image dimensions exceed {max_dimension} pixels after orientation adjustment."
                    )
                if transposed.width * transposed.height > max_pixels:
                    raise InvalidEvidenceImageError(
                        f"Image pixel count exceeds {max_pixels} pixels."
                    )

                image_bytes, norm_w, norm_h = _encode_clean_webp(
                    transposed,
                    max_edge=settings.evidence_normalized_max_edge,
                    max_bytes=max_file_bytes,
                )
                thumb_bytes, thumb_w, thumb_h = _encode_clean_webp(
                    transposed,
                    max_edge=settings.evidence_thumbnail_max_edge,
                    max_bytes=max_file_bytes,
                )
        except (UnsupportedImageFormatError, EvidenceUploadTooLargeError, InvalidEvidenceImageError):
            raise
        except Image.DecompressionBombError:
            raise InvalidEvidenceImageError("Image exceeds safe decompression limits.") from None
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
            raise InvalidEvidenceImageError("Image data is corrupted, truncated, or unreadable.") from None
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit

    return ProcessedEvidenceImage(
        source_mime_type=_MIME_BY_FORMAT[fmt],
        source_size_bytes=len(raw),
        source_sha256=source_sha256,
        mime_type="image/webp",
        image_bytes=image_bytes,
        file_size_bytes=len(image_bytes),
        width=norm_w,
        height=norm_h,
        content_sha256=hashlib.sha256(image_bytes).hexdigest(),
        thumbnail_bytes=thumb_bytes,
        thumbnail_size_bytes=len(thumb_bytes),
        thumbnail_width=thumb_w,
        thumbnail_height=thumb_h,
        thumbnail_sha256=hashlib.sha256(thumb_bytes).hexdigest(),
    )
