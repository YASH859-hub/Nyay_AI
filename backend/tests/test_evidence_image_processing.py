"""Offline tests for Phase 6.3 Pillow image validation, EXIF/GPS stripping, and captions."""

from __future__ import annotations

from io import BytesIO
import hashlib
import warnings

from PIL import Image, ImageDraw
import pytest

from backend.app.core.config import Settings
from backend.app.services.evidence_image_processing import (
    EvidenceUploadTooLargeError,
    InvalidEvidenceImageError,
    UnsupportedImageFormatError,
    normalize_evidence_caption,
    process_uploaded_image,
)


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def _make_image(
    fmt: str,
    *,
    size: tuple[int, int] = (800, 600),
    exif_orientation: int | None = None,
    with_gps: bool = False,
    quality: int = 90,
) -> bytes:
    img = Image.new("RGB", size, (25, 95, 165))
    draw = ImageDraw.Draw(img)
    # Paint distinctive asymmetrical corner marker so orientation transpose is verifiable
    draw.rectangle([0, 0, 120, 80], fill=(240, 200, 20))
    buf = BytesIO()
    save_kwargs: dict[str, object] = {"format": fmt}
    if fmt in {"JPEG", "WEBP"}:
        save_kwargs["quality"] = quality
    if exif_orientation is not None or with_gps:
        exif = Image.Exif()
        if exif_orientation is not None:
            exif[274] = exif_orientation
        if with_gps:
            exif[34853] = {1: "N", 2: (19.0, 8.0, 15.0)}
        save_kwargs["exif"] = exif.tobytes()
    img.save(buf, **save_kwargs)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("fmt", "mime", "filename"),
    [
        ("JPEG", "image/jpeg", "pothole.jpg"),
        ("PNG", "image/png", "road.png"),
        ("WEBP", "image/webp", "drain.webp"),
    ],
)
def test_valid_jpeg_png_webp_normalized_with_accurate_sha256(fmt: str, mime: str, filename: str) -> None:
    raw = _make_image(fmt, size=(1200, 900))
    s = _settings()
    proc = process_uploaded_image(
        raw_bytes=raw,
        declared_mime_type=mime,
        original_filename=filename,
        settings=s,
    )
    assert proc.source_mime_type == mime
    assert proc.source_size_bytes == len(raw)
    assert proc.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert proc.mime_type == "image/webp"
    assert proc.width == 1200 and proc.height == 900
    assert proc.thumbnail_width == 480 and proc.thumbnail_height == 360
    assert proc.content_sha256 == hashlib.sha256(proc.image_bytes).hexdigest()
    assert proc.thumbnail_sha256 == hashlib.sha256(proc.thumbnail_bytes).hexdigest()
    assert proc.content_sha256 != proc.source_sha256


def test_exif_gps_stripped_and_orientation_corrected_and_resized() -> None:
    raw = _make_image("JPEG", size=(3200, 1600), exif_orientation=6, with_gps=True)
    proc = process_uploaded_image(
        raw_bytes=raw,
        declared_mime_type="image/jpeg",
        original_filename="camera.JPEG",
        settings=_settings(),
    )
    # Orientation 6 rotates 3200x1600 -> 1600x3200, then resized to long edge <= 2560 -> 1280x2560
    assert (proc.width, proc.height) == (1280, 2560)
    assert (proc.thumbnail_width, proc.thumbnail_height) == (240, 480)
    for out_bytes in (proc.image_bytes, proc.thumbnail_bytes):
        with Image.open(BytesIO(out_bytes)) as parsed:
            assert not parsed.getexif()
            assert "exif" not in parsed.info
            assert "xmp" not in parsed.info


def test_rejects_corrupted_truncated_empty_oversized_and_bad_formats() -> None:
    s = _settings(
        evidence_max_dimension=480,
        evidence_normalized_max_edge=480,
        evidence_thumbnail_max_edge=120,
        evidence_max_pixels=100000,
    )

    # Empty
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=b"", declared_mime_type="image/jpeg", original_filename="a.jpg", settings=s)

    # Corrupted & truncated JPEG
    valid = _make_image("JPEG", size=(100, 100))
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=b"bad", declared_mime_type="image/jpeg", original_filename="a.jpg", settings=s)
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=valid[: len(valid) // 2], declared_mime_type="image/jpeg", original_filename="a.jpg", settings=s)

    # Oversized file (> 5 MiB)
    small_cap = _settings(evidence_max_file_bytes=65536)
    with pytest.raises(EvidenceUploadTooLargeError):
        process_uploaded_image(raw_bytes=b"0" * 65537, declared_mime_type="image/jpeg", original_filename="big.jpg", settings=small_cap)

    # Oversized dimension & pixel count
    over_dim = _make_image("PNG", size=(490, 100))
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=over_dim, declared_mime_type="image/png", original_filename="w.png", settings=s)

    over_px = _make_image("PNG", size=(350, 350))  # 122,500 > 100,000
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        with pytest.raises(InvalidEvidenceImageError):
            process_uploaded_image(raw_bytes=over_px, declared_mime_type="image/png", original_filename="px.png", settings=s)

    # Declared MIME & extension mismatch
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=valid, declared_mime_type="image/png", original_filename="a.png", settings=s)
    with pytest.raises(InvalidEvidenceImageError):
        process_uploaded_image(raw_bytes=valid, declared_mime_type="image/jpeg", original_filename="a.png", settings=s)

    # Unsupported formats: SVG, GIF, HEIC, PDF, HTML, EXE, animated PNG/WEBP
    for payload, mime, name in (
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml", "v.svg"),
        (b"GIF89a\x01\x00\x01\x00\x00\xff\x00,", "image/gif", "a.gif"),
        (b"ftypheic", "image/heic", "h.heic"),
        (b"%PDF-1.7", "application/pdf", "doc.pdf"),
        (b"<html><script>alert(1)</script></html>", "text/html", "x.html"),
        (b"MZ\x90\x00", "application/octet-stream", "run.exe"),
    ):
        with pytest.raises(UnsupportedImageFormatError):
            process_uploaded_image(raw_bytes=payload, declared_mime_type=mime, original_filename=name, settings=s)

    # Animated WebP & APNG rejected
    f1 = Image.new("RGB", (64, 64), (10, 20, 30))
    f2 = Image.new("RGB", (64, 64), (200, 50, 60))
    abuf = BytesIO()
    f1.save(abuf, format="WEBP", save_all=True, append_images=[f2], duration=100)
    with pytest.raises(UnsupportedImageFormatError):
        process_uploaded_image(raw_bytes=abuf.getvalue(), declared_mime_type="image/webp", original_filename="anim.webp", settings=s)

    apng_buf = BytesIO()
    f1.save(apng_buf, format="PNG", save_all=True, append_images=[f2], duration=100)
    with pytest.raises(UnsupportedImageFormatError):
        process_uploaded_image(raw_bytes=apng_buf.getvalue(), declared_mime_type="image/png", original_filename="anim.png", settings=s)


def test_multilingual_caption_validation_and_xss_blocking() -> None:
    assert normalize_evidence_caption(None) is None
    assert normalize_evidence_caption("   ") is None
    assert normalize_evidence_caption("  मुख्य रस्त्यावरील खड्डा दुरुस्त केला  ") == "मुख्य रस्त्यावरील खड्डा दुरुस्त केला"
    assert normalize_evidence_caption(" नाली की सफाई से पहले ") == "नाली की सफाई से पहले"

    for bad in (
        "<script>alert(1)</script>",
        "text\x00null",
        "line\nbreak",
        "x" * 301,
    ):
        with pytest.raises(InvalidEvidenceImageError):
            normalize_evidence_caption(bad)
