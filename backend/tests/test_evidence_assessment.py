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


def test_evidence_assessment_closes_db_session_before_downloads_caches_objects_and_redacts_note(
    monkeypatch,
):
    """P1-01, P2-01, P2-03: DB session closes prior to downloads, each attachment downloads once, and note PII is redacted."""
    import hashlib
    import io
    from contextlib import contextmanager
    from uuid import uuid4

    from PIL import Image

    from backend.app.core.config import get_settings
    from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
    from backend.app.schemas.evidence import EvidenceType
    from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
    from backend.app.services import evidence as ev_svc_mod
    from backend.app.services.evidence import EvidenceService

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (110, 130, 150)).save(buf, format="PNG")
    png_bytes = buf.getvalue()
    png_sha = hashlib.sha256(png_bytes).hexdigest()

    gid = uuid4()
    res_id = uuid4()

    class _FakeRow:
        def __init__(self, etype: str, rid=None) -> None:
            self.id = uuid4()
            self.grievance_id = gid
            self.evidence_type = etype
            self.resolution_id = rid
            self.storage_bucket = "grievance-evidence"
            self.storage_object_key = f"k/{self.id}.png"
            self.file_size_bytes = len(png_bytes)
            self.content_sha256 = png_sha

    class _FakeRes:
        id = res_id
        internal_resolution_notes = "Contact 9876543210 or officer@example.com after repair"

    class _FakeGrievance:
        id = gid
        department_id = "D002"
        citizen_id = uuid4()
        category_id = "C003"
        is_sensitive = False
        identity_hiding = False

    class _FakeRepo:
        def __init__(self, session) -> None:
            pass

        def get_grievance_by_id(self, _):
            return _FakeGrievance()

        def list_linked_for_comparison(self, _):
            return (
                [_FakeRow(EvidenceType.CITIZEN_INITIAL.value) for _ in range(3)]
                + [_FakeRow(EvidenceType.OFFICER_RESOLUTION.value, rid=res_id) for _ in range(3)]
            )

        def list_resolutions_for_grievance(self, _):
            return [_FakeRes()]

    open_sessions = 0
    open_during_download: list[int] = []

    @contextmanager
    def _tracking_opener():
        nonlocal open_sessions
        open_sessions += 1
        try:
            yield object()
        finally:
            open_sessions -= 1

    class _TrackingStorage:
        def __init__(self) -> None:
            self.calls = 0

        def download_object(self, *, bucket, object_key, max_bytes):
            open_during_download.append(open_sessions)
            self.calls += 1
            return png_bytes

    monkeypatch.setattr(ev_svc_mod, "EvidenceRepository", _FakeRepo)
    storage = _TrackingStorage()
    settings = get_settings().model_copy(update={"evidence_enabled": True})
    svc = EvidenceService(_tracking_opener, storage=storage, settings=settings)
    monkeypatch.setattr(svc, "_resolve_read_actor", lambda *a, **kw: ("STAFF", "OFFICER", True))
    monkeypatch.setattr(svc, "_effective_sensitivity", lambda *a, **kw: (False, False))

    staff = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )

    out = svc.assess_grievance_evidence(staff, gid)
    assert len(out) == 9
    # DB session was CLOSED before every storage download
    assert open_sessions == 0
    assert open_during_download == [0] * 6
    # Only 6 unique images downloaded (not 18!)
    assert storage.calls == 6
    # Phone and email redacted in officer_note
    assert out[0].officer_note is not None
    assert "9876543210" not in out[0].officer_note
    assert "officer@example.com" not in out[0].officer_note


def test_evidence_assessment_corrupt_image_returns_inconclusive_instead_of_500(monkeypatch):
    """P1-02: Corrupt image passing SHA-256 must return INCONCLUSIVE instead of raising ValueError/HTTP 500."""
    import hashlib
    from contextlib import contextmanager
    from uuid import uuid4

    from backend.app.core.config import get_settings
    from backend.app.intelligence.evidence.assessment import AssessmentStatus, Consistency
    from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
    from backend.app.schemas.evidence import EvidenceType
    from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
    from backend.app.services import evidence as ev_svc_mod
    from backend.app.services.evidence import EvidenceService

    bad_bytes = b"not-a-valid-image-payload"
    bad_sha = hashlib.sha256(bad_bytes).hexdigest()
    gid = uuid4()
    res_id = uuid4()

    class _FakeRow:
        def __init__(self, etype: str, rid=None) -> None:
            self.id = uuid4()
            self.grievance_id = gid
            self.evidence_type = etype
            self.resolution_id = rid
            self.storage_bucket = "grievance-evidence"
            self.storage_object_key = f"k/{self.id}.png"
            self.file_size_bytes = len(bad_bytes)
            self.content_sha256 = bad_sha

    class _FakeGrievance:
        id = gid
        department_id = "D002"
        citizen_id = uuid4()
        category_id = "C003"
        is_sensitive = False
        identity_hiding = False

    class _FakeRepo:
        def __init__(self, session) -> None:
            pass

        def get_grievance_by_id(self, _):
            return _FakeGrievance()

        def list_linked_for_comparison(self, _):
            return [
                _FakeRow(EvidenceType.CITIZEN_INITIAL.value),
                _FakeRow(EvidenceType.OFFICER_RESOLUTION.value, rid=res_id),
            ]

        def list_resolutions_for_grievance(self, _):
            return []

    @contextmanager
    def _opener():
        yield object()

    class _BadStorage:
        def download_object(self, *, bucket, object_key, max_bytes):
            return bad_bytes

    monkeypatch.setattr(ev_svc_mod, "EvidenceRepository", _FakeRepo)
    settings = get_settings().model_copy(update={"evidence_enabled": True})
    svc = EvidenceService(_opener, storage=_BadStorage(), settings=settings)
    monkeypatch.setattr(svc, "_resolve_read_actor", lambda *a, **kw: ("STAFF", "OFFICER", True))
    monkeypatch.setattr(svc, "_effective_sensitivity", lambda *a, **kw: (False, False))

    staff = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )

    out = svc.assess_grievance_evidence(staff, gid)
    assert len(out) == 1
    assert out[0].result.assessment == AssessmentStatus.INCONCLUSIVE
    assert out[0].result.repair_proven is False
    assert out[0].result.location_consistency == Consistency.UNKNOWN
    assert out[0].result.timestamp_consistency == Consistency.UNKNOWN
