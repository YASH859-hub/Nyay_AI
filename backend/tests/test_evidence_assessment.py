from datetime import UTC, datetime
from io import BytesIO

from PIL import Image, ImageDraw
from uuid import UUID

from backend.app.intelligence.evidence.assessment import (
    AssessmentStatus,
    Consistency,
    EvidenceImage,
    _difference_hash,
    _hash_distance,
    assess_evidence_pair,
    LinkedEvidenceAssessment,
    assess_linked_evidence_pair,
)


def _synthetic_png(*, inverted: bool = False) -> bytes:
    """Create a deterministic, high-contrast image for offline tests."""
    background = "black" if inverted else "white"
    foreground = "white" if inverted else "black"

    image = Image.new("RGB", (80, 60), background)
    draw = ImageDraw.Draw(image)
    draw.rectangle((15, 10, 55, 45), fill=foreground)

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_exact_reuse_is_flagged_and_missing_metadata_stays_unknown() -> None:
    image = _synthetic_png()

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image),
        EvidenceImage(image_bytes=image),
    )

    assert result.assessment == AssessmentStatus.HUMAN_REVIEW_REQUIRED
    assert result.possible_reuse is True
    assert result.location_consistency == Consistency.UNKNOWN
    assert result.timestamp_consistency == Consistency.UNKNOWN
    assert result.repair_proven is False
    assert any("Exact byte-for-byte" in item for item in result.observations)


def test_different_images_are_not_an_exact_reuse() -> None:
    result = assess_evidence_pair(
        EvidenceImage(image_bytes=_synthetic_png()),
        EvidenceImage(image_bytes=_synthetic_png(inverted=True)),
    )

    assert result.possible_reuse is False
    assert result.repair_proven is False
    assert any(
        "No close full-image or crop match" in item
        for item in result.observations
    )


def test_perceptual_hash_is_stable_across_image_encoding() -> None:
    image = Image.new("RGB", (120, 90), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 15, 85, 70), fill=(20, 40, 60))

    png_buffer = BytesIO()
    image.save(png_buffer, format="PNG")

    jpeg_buffer = BytesIO()
    image.save(jpeg_buffer, format="JPEG", quality=72)

    distance = _hash_distance(
        _difference_hash(png_buffer.getvalue()),
        _difference_hash(jpeg_buffer.getvalue()),
    )

    assert distance <= 8


def test_recompressed_copy_is_flagged_as_possible_reuse() -> None:
    original = Image.new("RGB", (120, 90), "white")
    draw = ImageDraw.Draw(original)
    draw.rectangle((20, 15, 85, 70), fill=(20, 40, 60))

    png_buffer = BytesIO()
    original.save(png_buffer, format="PNG")

    jpeg_buffer = BytesIO()
    original.save(jpeg_buffer, format="JPEG", quality=72)

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=png_buffer.getvalue()),
        EvidenceImage(image_bytes=jpeg_buffer.getvalue()),
    )

    assert result.possible_reuse is True
    assert result.repair_proven is False
    assert any("visually similar" in item for item in result.observations)


def test_cropped_copy_is_flagged_as_possible_reuse() -> None:
    original = Image.new("RGB", (160, 120), "white")
    draw = ImageDraw.Draw(original)
    draw.rectangle((35, 25, 125, 95), fill=(20, 40, 60))
    draw.ellipse((70, 40, 105, 75), fill=(220, 30, 40))

    before_buffer = BytesIO()
    original.save(before_buffer, format="PNG")

    cropped = original.crop((25, 15, 140, 105))
    after_buffer = BytesIO()
    cropped.save(after_buffer, format="JPEG", quality=78)

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=before_buffer.getvalue()),
        EvidenceImage(image_bytes=after_buffer.getvalue()),
    )

    assert result.possible_reuse is True
    assert result.repair_proven is False
    assert any("cropped" in item.lower() for item in result.observations)


def test_low_resolution_image_quality_is_reported_without_claiming_repair() -> None:
    image = _synthetic_png()

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image),
        EvidenceImage(image_bytes=image),
    )

    assert any(
        "resolution is low" in item.lower()
        for item in result.quality_observations
    )
    assert result.repair_proven is False


def test_locations_within_tolerance_match() -> None:
    image = _synthetic_png()
    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image, location=(19.15, 77.32)),
        EvidenceImage(image_bytes=image, location=(19.1501, 77.3201)),
    )

    assert result.location_consistency == Consistency.MATCH


def test_locations_beyond_tolerance_mismatch() -> None:
    image = _synthetic_png()
    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image, location=(19.15, 77.32)),
        EvidenceImage(image_bytes=image, location=(19.16, 77.32)),
    )

    assert result.location_consistency == Consistency.MISMATCH


def test_invalid_location_coordinates_are_rejected() -> None:
    image = _synthetic_png()

    try:
        assess_evidence_pair(
            EvidenceImage(image_bytes=image, location=(91.0, 77.32)),
            EvidenceImage(image_bytes=image, location=(19.15, 77.32)),
        )
    except ValueError as exc:
        assert "valid latitude and longitude" in str(exc)
    else:
        raise AssertionError("Invalid coordinates should be rejected.")


def test_trusted_capture_timestamps_are_compared_in_order() -> None:
    image = _synthetic_png()
    before_time = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
    after_time = datetime(2026, 5, 2, 10, 0, tzinfo=UTC)

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image, captured_at=before_time),
        EvidenceImage(image_bytes=image, captured_at=after_time),
    )

    assert result.timestamp_consistency == Consistency.MATCH


def test_reversed_trusted_capture_timestamps_are_mismatch() -> None:
    image = _synthetic_png()
    before_time = datetime(2026, 5, 2, 10, 0, tzinfo=UTC)
    after_time = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)

    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image, captured_at=before_time),
        EvidenceImage(image_bytes=image, captured_at=after_time),
    )

    assert result.timestamp_consistency == Consistency.MISMATCH

def test_assessment_result_keeps_existing_attachment_references() -> None:
    image = _synthetic_png()
    result = assess_evidence_pair(
        EvidenceImage(image_bytes=image),
        EvidenceImage(image_bytes=image),
    )
    before_id = UUID("11111111-1111-1111-1111-111111111111")
    after_id = UUID("22222222-2222-2222-2222-222222222222")

    linked = LinkedEvidenceAssessment(
        before_attachment_id=before_id,
        after_attachment_id=after_id,
        result=result,
        officer_note="Synthetic review note.",
    )

    assert linked.before_attachment_id == before_id
    assert linked.after_attachment_id == after_id
    assert linked.result.repair_proven is False
    assert linked.officer_note == "Synthetic review note."

def test_linked_assessment_trims_note_and_preserves_attachment_ids() -> None:
    image = _synthetic_png()
    before_id = UUID("11111111-1111-1111-1111-111111111111")
    after_id = UUID("22222222-2222-2222-2222-222222222222")

    linked = assess_linked_evidence_pair(
        before_attachment_id=before_id,
        after_attachment_id=after_id,
        before=EvidenceImage(image_bytes=image),
        after=EvidenceImage(image_bytes=image),
        officer_note="  Synthetic review note.  ",
    )

    assert linked.before_attachment_id == before_id
    assert linked.after_attachment_id == after_id
    assert linked.officer_note == "Synthetic review note."
    assert linked.result.repair_proven is False