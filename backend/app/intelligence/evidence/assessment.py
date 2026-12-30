"""Explainable, non-authoritative assessment of grievance evidence images."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import hashlib
from io import BytesIO
from math import asin, cos, radians, sin, sqrt
from uuid import UUID

from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError


PERCEPTUAL_HASH_DISTANCE_THRESHOLD = 8


class Consistency(StrEnum):
    """Whether available metadata values agree."""

    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    UNKNOWN = "UNKNOWN"


class AssessmentStatus(StrEnum):
    """Assessment outcome always retains human oversight."""

    HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True, slots=True)
class EvidenceAssessment:
    """Explainable signals about a before-and-after evidence pair."""

    assessment: AssessmentStatus
    possible_reuse: bool
    location_consistency: Consistency
    timestamp_consistency: Consistency
    quality_observations: tuple[str, ...]
    observations: tuple[str, ...]
    repair_proven: bool = False


@dataclass(frozen=True, slots=True)
class EvidenceImage:
    """Image bytes with optional trusted capture metadata."""

    image_bytes: bytes
    location: tuple[float, float] | None = None
    captured_at: datetime | None = None


def _sha256(image_bytes: bytes) -> str:
    """Return a stable digest for exact image byte comparison."""
    return hashlib.sha256(image_bytes).hexdigest()


def _difference_hash(image_bytes: bytes) -> int:
    """Build a 64-bit perceptual hash from horizontal grayscale gradients."""
    try:
        with Image.open(BytesIO(image_bytes)) as image:
            pixels = list(
                image.convert("L")
                .resize((9, 8), Image.Resampling.LANCZOS)
                .get_flattened_data()
            )
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Evidence bytes must contain a readable image.") from exc

    result = 0
    for row in range(8):
        for col in range(8):
            left = pixels[row * 9 + col]
            right = pixels[row * 9 + col + 1]
            result = (result << 1) | int(left > right)
    return result


def _hash_distance(first: int, second: int) -> int:
    """Count differing bits between two perceptual hashes."""
    return (first ^ second).bit_count()


def _quality_observations(image_bytes: bytes) -> tuple[str, ...]:
    """Return simple review signals; these are not proof of image authenticity."""
    try:
        with Image.open(BytesIO(image_bytes)) as source:
            image = source.convert("L")
            width, height = image.size
            mean_brightness = ImageStat.Stat(image).mean[0]
            edge_variance = ImageStat.Stat(
                image.filter(ImageFilter.FIND_EDGES)
            ).var[0]
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Evidence bytes must contain a readable image.") from exc

    flags: list[str] = []
    if width < 640 or height < 480:
        flags.append("Image resolution is low for field verification.")
    if mean_brightness < 20:
        flags.append("Image appears very dark.")
    elif mean_brightness > 235:
        flags.append("Image appears overexposed or very bright.")
    if edge_variance < 20:
        flags.append("Image may be blurry or lack visible detail.")

    return tuple(flags)


def _best_crop_hash_distance(
    reference_bytes: bytes,
    candidate_bytes: bytes,
) -> int:
    """Compare candidate hash against a bounded set of reference crop windows."""
    try:
        with (
            Image.open(BytesIO(reference_bytes)) as reference_source,
            Image.open(BytesIO(candidate_bytes)) as candidate_source,
        ):
            reference = reference_source.convert("RGB")
            candidate = candidate_source.convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Evidence bytes must contain readable images.") from exc

    candidate_ratio = candidate.width / candidate.height
    candidate_hash = _difference_hash(candidate_bytes)
    best_distance = 64

    for area_fraction in (0.55, 0.7, 0.75, 0.82, 0.92, 1.0):
        crop_height = int(reference.height * area_fraction)
        crop_width = int(crop_height * candidate_ratio)

        if crop_width > reference.width:
            crop_width = int(reference.width * area_fraction)
            crop_height = int(crop_width / candidate_ratio)

        if crop_width < 9 or crop_height < 8:
            continue

        max_left = reference.width - crop_width
        max_top = reference.height - crop_height

        for x_fraction in (0.0, 0.25, 0.5, 0.55, 0.75, 1.0):
            for y_fraction in (0.0, 0.5, 1.0):
                left = int(max_left * x_fraction)
                top = int(max_top * y_fraction)
                crop = reference.crop(
                    (left, top, left + crop_width, top + crop_height)
                )

                buffer = BytesIO()
                crop.save(buffer, format="PNG")
                distance = _hash_distance(
                    _difference_hash(buffer.getvalue()),
                    candidate_hash,
                )
                best_distance = min(best_distance, distance)

    return best_distance


def _location_distance_meters(
    first: tuple[float, float],
    second: tuple[float, float],
) -> float:
    """Calculate distance between (latitude, longitude) pairs."""
    for latitude, longitude in (first, second):
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("Location must contain valid latitude and longitude.")

    earth_radius_meters = 6_371_000
    lat1, lon1 = radians(first[0]), radians(first[1])
    lat2, lon2 = radians(second[0]), radians(second[1])
    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    haversine = (
        sin(delta_lat / 2) ** 2
        + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
    )
    return 2 * earth_radius_meters * asin(sqrt(min(1.0, haversine)))


def assess_evidence_pair(
    before: EvidenceImage,
    after: EvidenceImage,
    *,
    location_tolerance_meters: float = 100.0,
) -> EvidenceAssessment:
    """Assess reuse, quality and available metadata without proving repair."""
    if not before.image_bytes or not after.image_bytes:
        raise ValueError("Both evidence images must contain bytes.")
    if location_tolerance_meters < 0:
        raise ValueError("Location tolerance must not be negative.")

    exact_reuse = _sha256(before.image_bytes) == _sha256(after.image_bytes)
    perceptual_distance = _hash_distance(
        _difference_hash(before.image_bytes),
        _difference_hash(after.image_bytes),
    )

    crop_distance = 64
    if (
        not exact_reuse
        and perceptual_distance > PERCEPTUAL_HASH_DISTANCE_THRESHOLD
    ):
        crop_distance = _best_crop_hash_distance(
            before.image_bytes,
            after.image_bytes,
        )

    possible_reuse = (
        exact_reuse
        or perceptual_distance <= PERCEPTUAL_HASH_DISTANCE_THRESHOLD
        or crop_distance <= PERCEPTUAL_HASH_DISTANCE_THRESHOLD
    )
    observations: list[str] = []

    if exact_reuse:
        observations.append("Exact byte-for-byte image reuse detected.")
    elif perceptual_distance <= PERCEPTUAL_HASH_DISTANCE_THRESHOLD:
        observations.append(
            "Possible visually similar image detected "
            f"(perceptual distance {perceptual_distance}/64)."
        )
    elif crop_distance <= PERCEPTUAL_HASH_DISTANCE_THRESHOLD:
        observations.append(
            "Possible cropped copy detected "
            f"(best crop distance {crop_distance}/64)."
        )
    else:
        observations.append("No close full-image or crop match detected.")

    if before.location is None or after.location is None:
        location_consistency = Consistency.UNKNOWN
        observations.append(
            "Location consistency is unknown because location data is unavailable."
        )
    else:
        distance_meters = _location_distance_meters(
            before.location,
            after.location,
        )
        location_consistency = (
            Consistency.MATCH
            if distance_meters <= location_tolerance_meters
            else Consistency.MISMATCH
        )
        observations.append(
            "Location coordinates are within the configured tolerance."
            if location_consistency == Consistency.MATCH
            else "Location coordinates differ beyond the configured tolerance."
        )

    if before.captured_at is None or after.captured_at is None:
        timestamp_consistency = Consistency.UNKNOWN
        observations.append(
            "Timestamp consistency is unknown because trusted capture time is unavailable."
        )
    else:
        first_time = before.captured_at
        second_time = after.captured_at
        if first_time.utcoffset() is None or second_time.utcoffset() is None:
            timestamp_consistency = Consistency.UNKNOWN
            observations.append(
                "Timestamp consistency is unknown because a capture time lacks timezone information."
            )
        elif second_time >= first_time:
            timestamp_consistency = Consistency.MATCH
            observations.append(
                "Trusted after-photo capture time is not earlier than the before-photo time."
            )
        else:
            timestamp_consistency = Consistency.MISMATCH
            observations.append(
                "Trusted after-photo capture time is earlier than the before-photo time."
            )

    quality_observations = tuple(
        f"Before image: {item}"
        for item in _quality_observations(before.image_bytes)
    ) + tuple(
        f"After image: {item}"
        for item in _quality_observations(after.image_bytes)
    )
    observations.extend(quality_observations)

    return EvidenceAssessment(
        assessment=AssessmentStatus.HUMAN_REVIEW_REQUIRED,
        possible_reuse=possible_reuse,
        location_consistency=location_consistency,
        timestamp_consistency=timestamp_consistency,
        quality_observations=quality_observations,
        observations=tuple(observations),
        repair_proven=False,
    )

@dataclass(frozen=True, slots=True)
class LinkedEvidenceAssessment:
    """Internal assessment tied to its existing evidence attachments."""

    before_attachment_id: UUID
    after_attachment_id: UUID
    result: EvidenceAssessment
    officer_note: str | None = None

def assess_linked_evidence_pair(
    *,
    before_attachment_id: UUID,
    after_attachment_id: UUID,
    before: EvidenceImage,
    after: EvidenceImage,
    officer_note: str | None = None,
    location_tolerance_meters: float = 100.0,
) -> LinkedEvidenceAssessment:
    """Assess an existing pair and preserve attachment references and staff note."""
    cleaned_note = officer_note.strip() if officer_note else None
    if cleaned_note == "":
        cleaned_note = None

    result = assess_evidence_pair(
        before,
        after,
        location_tolerance_meters=location_tolerance_meters,
    )
    return LinkedEvidenceAssessment(
        before_attachment_id=before_attachment_id,
        after_attachment_id=after_attachment_id,
        result=result,
        officer_note=cleaned_note,
    )