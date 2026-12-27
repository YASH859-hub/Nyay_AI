"""Offline regression tests for Phase 6.3 FIX-02, FIX-03, FIX-04, FIX-05, E1 & E2."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import BytesIO
import uuid

from PIL import Image
import pytest
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.models.grievance import Grievance
from backend.app.models.grievance_attachment import GrievanceAttachment, GrievanceAttachmentAudit
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.evidence import (
    AttachmentUploadStatus,
    EvidenceAuditEventType,
    EvidenceType,
    EvidenceVariant,
)
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_feedback import (
    GrievanceConfirmResolutionRequest,
    GrievanceDisputeResolutionRequest,
)
from backend.app.schemas.grievance_workflow import (
    GrievanceAssignRequest,
    GrievanceResolveRequest,
    GrievanceStartWorkRequest,
)
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.evidence import EvidenceService
from backend.app.services.evidence_image_processing import process_uploaded_image
from backend.app.services.exceptions import (
    DuplicateEvidenceError,
    EvidenceQuotaExceededError,
    EvidenceStorageUnavailableError,
    IdempotencyConflictError,
    SensitiveEvidenceRestrictedError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.storage.exceptions import (
    StorageConflictError,
    StorageObjectNotFoundError,
    StorageUnavailableError,
)
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter
from backend.tests.test_evidence_service_and_api import _build_sqlite_env


def _img(color: tuple[int, int, int], *, settings: Settings):
    im = Image.new("RGB", (320, 240), color)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return process_uploaded_image(
        raw_bytes=buf.getvalue(),
        declared_mime_type="image/jpeg",
        original_filename="test.jpg",
        settings=settings,
    )


def _ctxs(ids):
    c1 = AuthenticatedUserContext(
        user_id=ids["c1"],
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    sup1 = AuthenticatedUserContext(
        user_id=ids["sup1"],
        platform_role=PlatformRole.STAFF,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.SUPERVISOR),),
    )
    off1 = AuthenticatedUserContext(
        user_id=ids["off1"],
        platform_role=PlatformRole.STAFF,
        is_active=True,
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
    )
    return c1, sup1, off1


def _new_grievance(SessionLocal, c1_ctx, now, *, is_sensitive: bool = False) -> uuid.UUID:
    with SessionLocal() as s:
        created, _ = GrievanceService(
            GrievanceRepository(s),
            GrievanceEventRepository(s),
            ProfileRepository(s),
            CategoryRepository(s),
            DepartmentRepository(s),
            TalukaRepository(s),
            clock=lambda: now,
        ).submit_grievance(
            c1_ctx,
            GrievanceCreateRequest(
                title="Integrity retry regression case",
                description="Offline regression case for storage integrity, retry, lease, and cleanup.",
                original_language=PreferredLanguage.ENGLISH,
                category_id="C017" if is_sensitive else "C001",
                taluka_name="Hadgaon",
            ),
            idempotency_key=uuid.uuid4(),
        )
        return created.grievance_id


def test_fix02_retry_revalidates_quota_and_duplicates_without_self_conflict() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_max_citizen_images=1,
            evidence_max_additional_images=1,
            evidence_max_resolution_images=1,
            evidence_max_dispute_images=1,
            evidence_max_reopen_images=1,
        )
        now = datetime(2026, 7, 2, 10, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, sup1, off1 = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)

        pa = _img((10, 20, 30), settings=settings)
        pb = _img((90, 80, 70), settings=settings)

        # Fail A -> upload B (fills quota=1) -> retry A fails with quota exceeded
        key_a = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("outage"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        up_b = svc.upload_citizen_attachment(c1, gid, pb, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)

        # Delete B -> retry A succeeds (no self-quota or self-dup!)
        svc.delete_attachment(c1, up_b.attachment.attachment_id)
        ok_a = svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        assert ok_a.attachment.upload_status == AttachmentUploadStatus.LINKED
        assert not ok_a.idempotent_replay

        # Replay returns idempotent_replay=True
        rep_a = svc.upload_citizen_attachment(c1, gid, pa, idempotency_key=key_a)
        assert rep_a.idempotent_replay is True

        # Assign & start work -> test CITIZEN_ADDITIONAL retry after duplicate
        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup1, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        p_add = _img((12, 130, 200), settings=settings)
        k_add = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("add fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=k_add)
        svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=uuid.uuid4())
        with pytest.raises(DuplicateEvidenceError):
            svc.upload_citizen_attachment(c1, gid, p_add, idempotency_key=k_add)

        # Resolve with officer evidence -> test CITIZEN_DISPUTE & CITIZEN_REOPEN retry quota
        p_res = _img((40, 200, 40), settings=settings)
        up_res = svc.upload_officer_resolution_evidence(off1, gid, p_res, expected_version=3, idempotency_key=uuid.uuid4())
        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.resolve_grievance(
                off1,
                gid,
                GrievanceResolveRequest(
                    expected_version=3,
                    public_resolution_summary="Completed road repair with full compaction.",
                    resolution_attachment_ids=[up_res.attachment.attachment_id],
                ),
                idempotency_key=uuid.uuid4(),
            )
        res_id = svc.get_evidence_comparison(c1, gid).resolution_cycles[0].resolution_id

        p_d1 = _img((210, 50, 50), settings=settings)
        p_d2 = _img((220, 90, 20), settings=settings)
        k_d1 = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("disp fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_d1, idempotency_key=k_d1)
        svc.upload_citizen_attachment(c1, gid, p_d2, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, p_d1, idempotency_key=k_d1)

        with SessionLocal() as s:
            GrievanceFeedbackService(
                GrievanceFeedbackRepository(s),
                GrievanceRepository(s),
                clock=lambda: now,
            ).confirm_resolution(
                c1,
                gid,
                GrievanceConfirmResolutionRequest(resolution_id=res_id, expected_version=4, rating=5),
                idempotency_key=uuid.uuid4(),
            )

        p_ro1 = _img((180, 40, 220), settings=settings)
        p_ro2 = _img((140, 40, 200), settings=settings)
        k_ro1 = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("reop fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_ro1, idempotency_key=k_ro1)
        svc.upload_citizen_attachment(c1, gid, p_ro2, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceQuotaExceededError):
            svc.upload_citizen_attachment(c1, gid, p_ro1, idempotency_key=k_ro1)
    finally:
        engine.dispose()


def test_fix03_active_lease_blocks_retry_delete_and_cleanup() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_processing_lease_seconds=120)
        now = datetime(2026, 7, 2, 11, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        p1 = _img((30, 60, 90), settings=settings)
        key = uuid.uuid4()

        # Fail once to create row, then simulate active lease in PENDING
        storage.inject_failure("upload_object", StorageUnavailableError("boom"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p1, idempotency_key=key)

        with SessionLocal() as s:
            att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid))
            assert att is not None
            att.upload_status = AttachmentUploadStatus.PENDING.value
            att.upload_attempt_id = uuid.uuid4()
            att.processing_lease_expires_at = now + timedelta(seconds=120)
            att.pending_expires_at = now - timedelta(seconds=10)
            att_id = att.id
            s.commit()

        # Retry, delete, and cleanup must all respect the active lease!
        with pytest.raises(IdempotencyConflictError):
            svc.upload_citizen_attachment(c1, gid, p1, idempotency_key=key)
        with pytest.raises(IdempotencyConflictError):
            svc.delete_attachment(c1, att_id)
        dry = svc.cleanup_expired_and_failed(confirm_delete=False)
        assert dry["candidates_found"] == 0
        assert dry["skipped_active"] == 1
    finally:
        engine.dispose()


def test_fix04_conflict_integrity_verification_never_deletes_corrupt_existing_object() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 2, 12, 0, tzinfo=UTC)
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        p1 = _img((55, 66, 77), settings=settings)

        class _ConflictStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self, mode: str) -> None:
                super().__init__()
                self.mode = mode
                self.deleted_keys: list[str] = []

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if self.mode == "matching":
                    self._objects[(bucket, object_key)] = (bytes(content), content_type, "fake-etag")
                    raise StorageConflictError("exists matching")
                if self.mode == "corrupt":
                    self._objects[(bucket, object_key)] = (b"X" * len(content), content_type, "fake-etag")
                    raise StorageConflictError("exists corrupt")
                if self.mode == "wrong_size":
                    self._objects[(bucket, object_key)] = (content + b"extra", content_type, "fake-etag")
                    raise StorageConflictError("exists oversized")
                if self.mode == "unavailable":
                    raise StorageConflictError("exists unreadable")
                if self.mode == "missing_then_ok":
                    self.mode = "normal"
                    raise StorageConflictError("vanished")
                return super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)

            def download_object(self, *, bucket, object_key, max_bytes=None):
                if self.mode == "unavailable":
                    raise StorageUnavailableError("get 503")
                return super().download_object(bucket=bucket, object_key=object_key, max_bytes=max_bytes)

            def delete_object(self, *, bucket, object_key):
                self.deleted_keys.append(object_key)
                return super().delete_object(bucket=bucket, object_key=object_key)

        # 1. Corrupt same-size object -> fails closed with STORAGE_OBJECT_INTEGRITY_MISMATCH and NEVER deletes
        s_corrupt = _ConflictStorage("corrupt")
        svc_corrupt = EvidenceService(opener_factory(), storage=s_corrupt, settings=settings, clock=lambda: now)
        with pytest.raises(EvidenceStorageUnavailableError):
            svc_corrupt.upload_citizen_attachment(c1, gid, p1, idempotency_key=uuid.uuid4())
        assert s_corrupt.deleted_keys == []
        with SessionLocal() as s:
            att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid))
            assert att is not None and att.failure_code == "STORAGE_OBJECT_INTEGRITY_MISMATCH"

        # 2. Oversized object -> fails closed without deleting
        gid2 = _new_grievance(SessionLocal, c1, now)
        s_size = _ConflictStorage("wrong_size")
        with pytest.raises(EvidenceStorageUnavailableError):
            EvidenceService(opener_factory(), storage=s_size, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid2, p1, idempotency_key=uuid.uuid4())
        assert s_size.deleted_keys == []

        # 3. Unreadable download on conflict -> fails closed with STORAGE_INTEGRITY_CHECK_FAILED
        gid3 = _new_grievance(SessionLocal, c1, now)
        s_unavail = _ConflictStorage("unavailable")
        with pytest.raises(EvidenceStorageUnavailableError):
            EvidenceService(opener_factory(), storage=s_unavail, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid3, p1, idempotency_key=uuid.uuid4())
        with SessionLocal() as s:
            att3 = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid3))
            assert att3 is not None and att3.failure_code == "STORAGE_INTEGRITY_CHECK_FAILED"

        # 4. Matching SHA-256 on conflict -> succeeds cleanly!
        gid4 = _new_grievance(SessionLocal, c1, now)
        s_match = _ConflictStorage("matching")
        res_match = EvidenceService(opener_factory(), storage=s_match, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid4, p1, idempotency_key=uuid.uuid4())
        assert res_match.attachment.upload_status == AttachmentUploadStatus.LINKED

        # 5. Missing on conflict -> uploads cleanly once!
        gid5 = _new_grievance(SessionLocal, c1, now)
        s_miss = _ConflictStorage("missing_then_ok")
        res_miss = EvidenceService(opener_factory(), storage=s_miss, settings=settings, clock=lambda: now).upload_citizen_attachment(c1, gid5, p1, idempotency_key=uuid.uuid4())
        assert res_miss.attachment.upload_status == AttachmentUploadStatus.LINKED

        # 6. skip_storage_upload=True with corrupted stored object -> fails closed without deleting!
        gid6 = _new_grievance(SessionLocal, c1, now)
        mem6 = InMemoryEvidenceStorageAdapter()
        svc6 = EvidenceService(opener_factory(), storage=mem6, settings=settings, clock=lambda: now)
        k6 = uuid.uuid4()
        mem6.inject_failure("upload_object", StorageUnavailableError("fail"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc6.upload_citizen_attachment(c1, gid6, p1, idempotency_key=k6)
        with SessionLocal() as s:
            att6 = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid6))
            assert att6 is not None
            att6.storage_object_written = True
            att6.thumbnail_object_written = True
            ik6, tk6 = att6.storage_object_key, att6.thumbnail_object_key
            s.commit()
        mem6._objects[("grievance-evidence", ik6)] = (b"corrupted-bytes", "image/webp", "etag")
        mem6._objects[("grievance-evidence", tk6)] = (p1.thumbnail_bytes, "image/webp", "etag")
        with pytest.raises(EvidenceStorageUnavailableError):
            svc6.upload_citizen_attachment(c1, gid6, p1, idempotency_key=k6)
        assert mem6.object_exists(bucket="grievance-evidence", object_key=ik6)
    finally:
        engine.dispose()


def test_fix05_abandoned_ready_cleanup_and_partial_failure_recovery() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_ready_retention_seconds=600)
        now = datetime(2026, 7, 2, 13, 0, tzinfo=UTC)
        storage = InMemoryEvidenceStorageAdapter()
        c1, sup1, off1 = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)

        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup1, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        up = svc.upload_officer_resolution_evidence(off1, gid, _img((10, 120, 40), settings=settings), expected_version=3, idempotency_key=uuid.uuid4())
        att_id = up.attachment.attachment_id

        # Fresh READY is NOT cleaned
        assert svc.cleanup_expired_and_failed(confirm_delete=False)["candidates_found"] == 0

        # After retention: partial delete failure (thumb fails) leaves DELETE_PENDING with img flag false and ZERO CLEANUP_COMPLETED audit
        class _FailThumbOnceStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self, base: InMemoryEvidenceStorageAdapter) -> None:
                super().__init__()
                self._objects = base._objects
                self.failed = False

            def delete_object(self, *, bucket, object_key):
                if not self.failed and object_key.endswith("thumbnail.webp"):
                    self.failed = True
                    raise StorageUnavailableError("thumb delete 503")
                return super().delete_object(bucket=bucket, object_key=object_key)

        wrap = _FailThumbOnceStorage(storage)
        later = EvidenceService(opener_factory(), storage=wrap, settings=settings, clock=lambda: now + timedelta(seconds=700))
        first = later.cleanup_expired_and_failed(confirm_delete=True)
        assert first["candidates_found"] == 1
        assert first["deleted_count"] == 0
        assert first["storage_errors"] == 1

        with SessionLocal() as s:
            att = s.get(GrievanceAttachment, att_id)
            assert att is not None
            assert att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert att.storage_object_written is False
            assert att.thumbnail_object_written is True
            aud_cnt = s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att_id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count()
            assert aud_cnt == 0

        # Second cleanup pass succeeds and writes exactly ONE CLEANUP_COMPLETED audit row
        second = later.cleanup_expired_and_failed(confirm_delete=True)
        assert second["deleted_count"] == 1
        assert second["storage_errors"] == 0
        third = later.cleanup_expired_and_failed(confirm_delete=True)
        assert third["candidates_found"] == 0
        with SessionLocal() as s:
            aud_cnt = s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att_id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count()
            assert aud_cnt == 1
    finally:
        engine.dispose()


def test_e2_post_sign_sensitivity_revocation_blocks_url_release() -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True)
        now = datetime(2026, 7, 2, 14, 0, tzinfo=UTC)
        c1, sup1, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)

        class _MutateSensitivityOnSignStorage(InMemoryEvidenceStorageAdapter):
            def create_signed_url(self, *, bucket, object_key, expires_in_seconds):
                url = super().create_signed_url(bucket=bucket, object_key=object_key, expires_in_seconds=expires_in_seconds)
                with SessionLocal() as s:
                    g = s.get(Grievance, gid)
                    assert g is not None
                    g.is_sensitive = True
                    g.auto_resolution_allowed = False
                    s.commit()
                return url

        storage = _MutateSensitivityOnSignStorage()
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        up = svc.upload_citizen_attachment(c1, gid, _img((20, 40, 60), settings=settings), idempotency_key=uuid.uuid4())

        with pytest.raises(SensitiveEvidenceRestrictedError):
            svc.get_attachment_access(sup1, up.attachment.attachment_id, variant=EvidenceVariant.THUMBNAIL)

        with SessionLocal() as s:
            denied = s.query(GrievanceAttachmentAudit).filter_by(
                attachment_id=up.attachment.attachment_id,
                event_type=EvidenceAuditEventType.ACCESS_DENIED.value,
            ).count()
            issued = s.query(GrievanceAttachmentAudit).filter_by(
                attachment_id=up.attachment.attachment_id,
                event_type=EvidenceAuditEventType.SIGNED_ACCESS_ISSUED.value,
            ).count()
            assert denied == 1
            assert issued == 0
    finally:
        engine.dispose()


def test_fix03_stale_worker_failure_after_takeover_and_cleanup_races() -> None:
    import hashlib
    import threading
    from concurrent.futures import ThreadPoolExecutor

    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_processing_lease_seconds=120,
            evidence_pending_ttl_seconds=60,
        )
        now = datetime(2026, 7, 2, 15, 0, tzinfo=UTC)
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        p1 = _img((45, 120, 195), settings=settings)

        # 1. Worker A writes full image, pauses & fails thumb after Worker B takes over and finalizes
        entered = threading.Event()
        release = threading.Event()

        class _RaceStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self._paused = False
                self._g = threading.Lock()
                self.deleted: list[str] = []

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if object_key.endswith("thumbnail.webp"):
                    do_pause = False
                    with self._g:
                        if not self._paused:
                            self._paused = True
                            do_pause = True
                    if do_pause:
                        entered.set()
                        assert release.wait(timeout=10)
                        raise StorageUnavailableError("worker A thumb failed after lease expired")
                return super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)

            def delete_object(self, *, bucket, object_key):
                self.deleted.append(object_key)
                return super().delete_object(bucket=bucket, object_key=object_key)

        storage = _RaceStorage()
        key = uuid.uuid4()
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut_a = pool.submit(
                lambda: EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    c1, gid, p1, idempotency_key=key
                )
            )
            try:
                assert entered.wait(timeout=10)
                t_b = now + timedelta(seconds=121)
                res_b = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: t_b).upload_citizen_attachment(
                    c1, gid, p1, idempotency_key=key
                )
                assert res_b.attachment.upload_status == AttachmentUploadStatus.LINKED
            finally:
                release.set()
            with pytest.raises(EvidenceStorageUnavailableError):
                fut_a.result(timeout=10)

        assert storage.deleted == []
        with SessionLocal() as s:
            att = s.get(GrievanceAttachment, res_b.attachment.attachment_id)
            assert att is not None
            assert att.upload_status == AttachmentUploadStatus.LINKED.value
            assert att.storage_object_written is True and att.thumbnail_object_written is True
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=att.storage_object_key)).hexdigest() == att.content_sha256
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=att.thumbnail_object_key)).hexdigest() == att.thumbnail_sha256
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att.id, event_type=EvidenceAuditEventType.UPLOAD_COMPLETED.value).count() == 1
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att.id, event_type=EvidenceAuditEventType.EVIDENCE_LINKED.value).count() == 1
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att.id, event_type=EvidenceAuditEventType.UPLOAD_FAILED.value).count() == 0

            # Stale _mark_upload_failed call cannot downgrade LINKED evidence
            EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)._mark_upload_failed(
                attachment_id=att.id,
                attempt_id=uuid.uuid4(),
                expected_reservation_version=1,
                grievance_id=gid,
                actor_user_id=c1.user_id,
                actor_role="CITIZEN",
                full_written=False,
                thumb_written=False,
                failure_code="STALE",
            )
            s.expire_all()
            att2 = s.get(GrievanceAttachment, res_b.attachment.attachment_id)
            assert att2 is not None and att2.upload_status == AttachmentUploadStatus.LINKED.value

        # 2. Cleanup vs retry and cleanup vs finalization ownership competition
        gid2 = _new_grievance(SessionLocal, c1, now)
        entered2 = threading.Event()
        release2 = threading.Event()

        class _PauseFirstUpload(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self._p = False

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if not self._p:
                    self._p = True
                    entered2.set()
                    assert release2.wait(timeout=10)
                return super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)

        s2 = _PauseFirstUpload()
        k2 = uuid.uuid4()
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut2 = pool.submit(
                lambda: EvidenceService(opener_factory(), storage=s2, settings=settings, clock=lambda: now).upload_citizen_attachment(
                    c1, gid2, p1, idempotency_key=k2
                )
            )
            try:
                assert entered2.wait(timeout=10)
                # After lease + pending expiry, cleanup takes exclusive DELETE_PENDING ownership and deletes
                t_clean = now + timedelta(seconds=125)
                clean_svc = EvidenceService(opener_factory(), storage=s2, settings=settings, clock=lambda: t_clean)
                res_c = clean_svc.cleanup_expired_and_failed(confirm_delete=True)
                assert res_c["deleted_count"] == 1
                # Retry against deleted reservation is refused
                with pytest.raises(IdempotencyConflictError):
                    clean_svc.upload_citizen_attachment(c1, gid2, p1, idempotency_key=k2)
            finally:
                release2.set()
            # Stale worker resuming finalization fails with IdempotencyConflictError (never downgrades/corrupts)
            with pytest.raises(IdempotencyConflictError):
                fut2.result(timeout=10)
    finally:
        engine.dispose()


def test_fix04_quarantine_ambiguous_timeout_reconciliation_and_cleanup_bounds() -> None:
    from backend.app.services.exceptions import EvidenceForbiddenError
    from scripts.cleanup_grievance_evidence import main as cleanup_cli_main

    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(_env_file=None, evidence_enabled=True, evidence_pending_ttl_seconds=60)
        now = datetime(2026, 7, 2, 16, 0, tzinfo=UTC)
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        p_ok = _img((10, 200, 10), settings=settings)
        p_to = _img((200, 10, 10), settings=settings)
        p_miss_thm = _img((10, 10, 200), settings=settings)
        p_miss_img = _img((200, 200, 10), settings=settings)
        p_quar = _img((120, 40, 180), settings=settings)

        # 1. Invalid cleanup bounds rejected at service & CLI layers
        base_svc = EvidenceService(opener_factory(), storage=InMemoryEvidenceStorageAdapter(), settings=settings, clock=lambda: now)
        for bad_bs in (0, -1, 501, True):
            with pytest.raises(ValueError):
                base_svc.cleanup_expired_and_failed(batch_size=bad_bs)  # type: ignore[arg-type]
        for bad_ret in (0, -10, 59, 2592001, False):
            with pytest.raises(ValueError):
                base_svc.cleanup_expired_and_failed(ready_retention_seconds=bad_ret)  # type: ignore[arg-type]
        assert cleanup_cli_main(["--batch-size", "0"]) == 2
        assert cleanup_cli_main(["--ready-retention-seconds", "0"]) == 2
        assert cleanup_cli_main(["--ready-retention-seconds", "-5"]) == 2

        # 2. Storage accepts upload then client times out (written=False) -> cleanup reconciles & deletes
        class _AcceptThenTimeoutStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self.timeout_on_img = False
                self.corrupt_on_conflict = False
                self.fail_download_once = False

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                if self.corrupt_on_conflict:
                    self._objects[(bucket, object_key)] = (b"Z" * len(content), content_type, "etag")
                    raise StorageConflictError("corrupt")
                res = super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)
                if self.timeout_on_img and object_key.endswith("image.webp"):
                    self.timeout_on_img = False
                    raise StorageUnavailableError("client timeout after server write")
                return res

            def download_object(self, *, bucket, object_key, max_bytes=None):
                if self.fail_download_once:
                    self.fail_download_once = False
                    raise StorageUnavailableError("transient download 503")
                return super().download_object(bucket=bucket, object_key=object_key, max_bytes=max_bytes)

        storage = _AcceptThenTimeoutStorage()
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)

        # Historical linked photo (must stay untouched!)
        linked_res = svc.upload_citizen_attachment(c1, gid, p_ok, idempotency_key=uuid.uuid4())
        assert linked_res.attachment.upload_status == AttachmentUploadStatus.LINKED

        # Ambiguous timeout: full image written to Storage, DB has storage_object_written=False
        storage.timeout_on_img = True
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_to, idempotency_key=uuid.uuid4())

        # Missing thumb with existing full image (and vice versa)
        with pytest.raises(EvidenceStorageUnavailableError):
            storage.inject_failure("upload_object", StorageUnavailableError("fail img"))
            svc.upload_citizen_attachment(c1, gid, p_miss_thm, idempotency_key=uuid.uuid4())
        with pytest.raises(EvidenceStorageUnavailableError):
            storage.inject_failure("upload_object", StorageUnavailableError("fail img2"))
            svc.upload_citizen_attachment(c1, gid, p_miss_img, idempotency_key=uuid.uuid4())

        # Populate exact matching full image for miss_thm, exact matching thumb for miss_img while DB flags stay False
        with SessionLocal() as s:
            rows = s.scalars(select(GrievanceAttachment).where(GrievanceAttachment.upload_status == "FAILED")).all()
            by_sha = {r.content_sha256: r for r in rows}
            r_to = by_sha[p_to.content_sha256]
            assert r_to.storage_object_written is False and storage.object_exists(bucket="grievance-evidence", object_key=r_to.storage_object_key)
            r_mt = by_sha[p_miss_thm.content_sha256]
            storage._objects[("grievance-evidence", r_mt.storage_object_key)] = (p_miss_thm.image_bytes, "image/webp", "e1")
            r_mi = by_sha[p_miss_img.content_sha256]
            storage._objects[("grievance-evidence", r_mi.thumbnail_object_key)] = (p_miss_img.thumbnail_bytes, "image/webp", "e2")

        # Quarantined integrity mismatch row
        storage.corrupt_on_conflict = True
        quar_key = uuid.uuid4()
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.upload_citizen_attachment(c1, gid, p_quar, idempotency_key=quar_key)
        storage.corrupt_on_conflict = False

        with SessionLocal() as s:
            r_q = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.content_sha256 == p_quar.content_sha256))
            assert r_q is not None and r_q.failure_code == "STORAGE_OBJECT_INTEGRITY_MISMATCH"
            quar_id, quar_img_key = r_q.id, r_q.storage_object_key

        later = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now + timedelta(seconds=300))

        # Dry-run produces zero mutations
        dry = later.cleanup_expired_and_failed(confirm_delete=False)
        assert dry["candidates_found"] == 3
        assert dry["deleted_count"] == 0
        assert dry["quarantined_skipped"] == 1

        # Temporary verification failure on 1st pass leaves that row recoverable, cleans the other 2
        storage.fail_download_once = True
        pass1 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert pass1["candidates_found"] == 3
        assert pass1["deleted_count"] == 2
        assert pass1["storage_errors"] == 1
        assert pass1["quarantined_skipped"] == 1

        # Second pass cleans the temporarily-unavailable row
        pass2 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert pass2["candidates_found"] == 1
        assert pass2["deleted_count"] == 1
        assert pass2["storage_errors"] == 0
        assert pass2["quarantined_skipped"] == 1

        # Repeated cleanup after completion does nothing and adds no duplicate audits
        pass3 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert pass3["candidates_found"] == 0
        assert pass3["deleted_count"] == 0

        # Quarantined row and object are strictly preserved; retry & delete both refuse
        assert storage.object_exists(bucket="grievance-evidence", object_key=quar_img_key)
        with pytest.raises(EvidenceStorageUnavailableError):
            later.upload_citizen_attachment(c1, gid, p_quar, idempotency_key=quar_key)
        with pytest.raises(EvidenceForbiddenError):
            later.delete_attachment(c1, quar_id)

        # Historical linked photograph untouched & all 3 reconciled rows marked DELETED with exact objects removed
        with SessionLocal() as s:
            linked_att = s.get(GrievanceAttachment, linked_res.attachment.attachment_id)
            assert linked_att is not None and linked_att.upload_status == AttachmentUploadStatus.LINKED.value
            assert storage.object_exists(bucket="grievance-evidence", object_key=linked_att.storage_object_key)
            for sha in (p_to.content_sha256, p_miss_thm.content_sha256, p_miss_img.content_sha256):
                att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.content_sha256 == sha))
                assert att is not None and att.upload_status == AttachmentUploadStatus.DELETED.value
                assert not storage.object_exists(bucket="grievance-evidence", object_key=att.storage_object_key)
                assert not storage.object_exists(bucket="grievance-evidence", object_key=att.thumbnail_object_key)
                assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att.id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 1
    finally:
        engine.dispose()


def test_fix03_deletion_absence_verification_across_cleanup_delete_and_compensation() -> None:
    """FIX-03: Every deletion path verifies object_exists()==False before marking cleared or DELETED."""
    from backend.app.services.exceptions import EvidenceForbiddenError
    from backend.app.storage.exceptions import StoragePermissionError

    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_ready_retention_seconds=600,
            evidence_pending_ttl_seconds=60,
        )
        now = datetime(2026, 7, 3, 10, 0, tzinfo=UTC)
        c1, sup1, off1 = _ctxs(ids)

        class _DeletionFaultStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self.mode: str = "normal"
                self.fail_key_suffix: str | None = None

            def delete_object(self, *, bucket, object_key):
                if self.fail_key_suffix is None or object_key.endswith(self.fail_key_suffix):
                    if self.mode == "noop_true":
                        return True  # Lies that delete succeeded while object stays present!
                    if self.mode == "noop_false":
                        return False  # Returns False while object stays present!
                    if self.mode == "perm_error":
                        raise StoragePermissionError("delete 403 denied")
                    if self.mode == "unavail_error":
                        raise StorageUnavailableError("delete 503 unavailable")
                return super().delete_object(bucket=bucket, object_key=object_key)

            def object_exists(self, *, bucket, object_key):
                if self.fail_key_suffix is None or object_key.endswith(self.fail_key_suffix):
                    if self.mode == "exists_timeout":
                        raise StorageUnavailableError("HEAD/exists timed out")
                return super().object_exists(bucket=bucket, object_key=object_key)

        storage = _DeletionFaultStorage()
        svc = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        later = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now + timedelta(seconds=700))

        # Helper to create an abandoned READY officer attachment for cleanup tests
        def _seed_abandoned_ready(color: tuple[int, int, int]) -> uuid.UUID:
            gid = _new_grievance(SessionLocal, c1, now)
            with SessionLocal() as s:
                wf = GrievanceWorkflowService(
                    GrievanceWorkflowRepository(s),
                    GrievanceRepository(s),
                    CategoryRepository(s),
                    DepartmentRepository(s),
                    clock=lambda: now,
                )
                wf.assign_grievance(sup1, gid, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
                wf.start_work(off1, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())
            up = svc.upload_officer_resolution_evidence(off1, gid, _img(color, settings=settings), expected_version=3, idempotency_key=uuid.uuid4())
            return up.attachment.attachment_id

        # Case 1: delete_object returns True while object_exists still returns True (cleanup + delete_attachment)
        att1 = _seed_abandoned_ready((11, 22, 33))
        storage.mode = "noop_true"
        r1 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r1["candidates_found"] == 1 and r1["deleted_count"] == 0 and r1["storage_errors"] == 1
        with SessionLocal() as s:
            row1 = s.get(GrievanceAttachment, att1)
            assert row1 is not None and row1.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert row1.storage_object_written is True and row1.thumbnail_object_written is True
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att1, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 0

        # Case 2: delete_object returns False while object_exists still returns True -> stays DELETE_PENDING
        storage.mode = "noop_false"
        r2 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r2["candidates_found"] == 1 and r2["deleted_count"] == 0 and r2["storage_errors"] == 1
        with SessionLocal() as s:
            row2 = s.get(GrievanceAttachment, att1)
            assert row2 is not None and row2.upload_status == AttachmentUploadStatus.DELETE_PENDING.value

        # Case 4: object_exists verification times out after delete -> stays DELETE_PENDING, recoverable
        storage.mode = "exists_timeout"
        r4 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r4["candidates_found"] == 1 and r4["deleted_count"] == 0 and r4["storage_errors"] == 1
        with SessionLocal() as s:
            row4 = s.get(GrievanceAttachment, att1)
            assert row4 is not None and row4.upload_status == AttachmentUploadStatus.DELETE_PENDING.value

        # Case 3: delete_object returns False while object_exists returns False (already removed) -> succeeds -> DELETED!
        storage.mode = "normal"
        r3 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r3["candidates_found"] == 1 and r3["deleted_count"] == 1 and r3["storage_errors"] == 0
        with SessionLocal() as s:
            row3 = s.get(GrievanceAttachment, att1)
            assert row3 is not None and row3.upload_status == AttachmentUploadStatus.DELETED.value
            assert row3.storage_object_written is False and row3.thumbnail_object_written is False
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att1, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 1

        # Case 8: Repeated cleanup execution -> 0 candidates, still exactly 1 CLEANUP_COMPLETED audit
        r8 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r8["candidates_found"] == 0 and r8["deleted_count"] == 0
        with SessionLocal() as s:
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att1, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 1

        # Cases 5 & 6: Full image deleted & confirmed absent, thumbnail deletion fails -> partial flags + retry succeeds
        att5 = _seed_abandoned_ready((44, 55, 66))
        storage.mode = "unavail_error"
        storage.fail_key_suffix = "thumbnail.webp"
        r5 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r5["candidates_found"] == 1 and r5["deleted_count"] == 0 and r5["storage_errors"] == 1
        with SessionLocal() as s:
            row5 = s.get(GrievanceAttachment, att5)
            assert row5 is not None and row5.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert row5.storage_object_written is False and row5.thumbnail_object_written is True
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att5, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 0

        storage.mode = "normal"
        storage.fail_key_suffix = None
        r6 = later.cleanup_expired_and_failed(confirm_delete=True)
        assert r6["candidates_found"] == 1 and r6["deleted_count"] == 1 and r6["storage_errors"] == 0
        with SessionLocal() as s:
            row6 = s.get(GrievanceAttachment, att5)
            assert row6 is not None and row6.upload_status == AttachmentUploadStatus.DELETED.value
            assert row6.storage_object_written is False and row6.thumbnail_object_written is False
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att5, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 1

        # Case 7: StoragePermissionError during delete_attachment -> stays DELETE_PENDING, recoverable on retry
        gid7 = _new_grievance(SessionLocal, c1, now)
        up7 = svc.upload_citizen_attachment(c1, gid7, _img((77, 88, 99), settings=settings), idempotency_key=uuid.uuid4())
        att7 = up7.attachment.attachment_id

        storage.mode = "perm_error"
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.delete_attachment(c1, att7)
        with SessionLocal() as s:
            row7 = s.get(GrievanceAttachment, att7)
            assert row7 is not None and row7.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert row7.storage_object_written is True and row7.processing_lease_expires_at is None
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att7, event_type=EvidenceAuditEventType.EVIDENCE_DELETED.value).count() == 0

        # Also test delete_attachment with noop_true -> refuses to mark DELETED!
        storage.mode = "noop_true"
        with pytest.raises(EvidenceStorageUnavailableError):
            svc.delete_attachment(c1, att7)
        with SessionLocal() as s:
            row7b = s.get(GrievanceAttachment, att7)
            assert row7b is not None and row7b.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att7, event_type=EvidenceAuditEventType.EVIDENCE_DELETED.value).count() == 0

        # Retry delete_attachment once storage recovers -> succeeds -> DELETED with 1 EVIDENCE_DELETED audit
        storage.mode = "normal"
        del_res = svc.delete_attachment(c1, att7)
        assert del_res.upload_status == AttachmentUploadStatus.DELETED
        with SessionLocal() as s:
            row7c = s.get(GrievanceAttachment, att7)
            assert row7c is not None and row7c.upload_status == AttachmentUploadStatus.DELETED.value
            assert not storage.object_exists(bucket="grievance-evidence", object_key=row7c.storage_object_key)
            assert not storage.object_exists(bucket="grievance-evidence", object_key=row7c.thumbnail_object_key)
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=att7, event_type=EvidenceAuditEventType.EVIDENCE_DELETED.value).count() == 1

        # Compensation cleanup (_best_effort_cleanup_objects) also verifies object_exists()==False
        gid_comp = _new_grievance(SessionLocal, c1, now)
        with SessionLocal() as s:
            wf = GrievanceWorkflowService(
                GrievanceWorkflowRepository(s),
                GrievanceRepository(s),
                CategoryRepository(s),
                DepartmentRepository(s),
                clock=lambda: now,
            )
            wf.assign_grievance(sup1, gid_comp, GrievanceAssignRequest(officer_membership_id=ids["off1_mem"], expected_version=1), idempotency_key=uuid.uuid4())
            wf.start_work(off1, gid_comp, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

        class _DeactivateThenNoopDeleteStorage(_DeletionFaultStorage):
            def __init__(self) -> None:
                super().__init__()
                self.resolved = False
                self.mode = "noop_true"

            def upload_object(self, *, bucket, object_key, content, content_type, upsert=False):
                res = super().upload_object(bucket=bucket, object_key=object_key, content=content, content_type=content_type, upsert=upsert)
                if not self.resolved and object_key.endswith("thumbnail.webp"):
                    self.resolved = True
                    with SessionLocal() as s:
                        GrievanceWorkflowService(
                            GrievanceWorkflowRepository(s),
                            GrievanceRepository(s),
                            CategoryRepository(s),
                            DepartmentRepository(s),
                            clock=lambda: now,
                        ).resolve_grievance(
                            off1,
                            gid_comp,
                            GrievanceResolveRequest(
                                expected_version=3,
                                public_resolution_summary="Resolved mid-upload to trigger compensation.",
                            ),
                            idempotency_key=uuid.uuid4(),
                        )
                return res

        comp_storage = _DeactivateThenNoopDeleteStorage()
        comp_svc = EvidenceService(opener_factory(), storage=comp_storage, settings=settings, clock=lambda: now)
        with pytest.raises(EvidenceForbiddenError):
            comp_svc.upload_officer_resolution_evidence(off1, gid_comp, _img((123, 45, 67), settings=settings), expected_version=3, idempotency_key=uuid.uuid4())

        with SessionLocal() as s:
            comp_att = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid_comp))
            assert comp_att is not None
            # Because delete_object lied (noop_true), compensation MUST NOT mark DELETED!
            assert comp_att.upload_status == AttachmentUploadStatus.DELETE_PENDING.value
            assert comp_att.processing_lease_expires_at is None
            assert comp_att.storage_object_written is True
            assert comp_storage.object_exists(bucket="grievance-evidence", object_key=comp_att.storage_object_key)

        # Once storage actually deletes, cleanup finishes the DELETE_PENDING row cleanly
        comp_storage.mode = "normal"
        comp_later = EvidenceService(opener_factory(), storage=comp_storage, settings=settings, clock=lambda: now + timedelta(seconds=700))
        comp_done = comp_later.cleanup_expired_and_failed(confirm_delete=True)
        assert comp_done["deleted_count"] == 1 and comp_done["storage_errors"] == 0
    finally:
        engine.dispose()


def test_fix04_delayed_stale_delete_after_lease_expiry_cannot_destroy_replacement_evidence() -> None:
    """FIX-04: Delayed HTTP DELETE initiated before lease expiry completing afterward never harms replacement evidence."""
    import hashlib
    import threading
    from concurrent.futures import ThreadPoolExecutor

    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_processing_lease_seconds=120,
            evidence_pending_ttl_seconds=60,
        )
        now = datetime(2026, 7, 3, 12, 0, tzinfo=UTC)
        c1, _, _ = _ctxs(ids)
        gid = _new_grievance(SessionLocal, c1, now)
        p_img = _img((88, 144, 210), settings=settings)

        # Fail initial upload so row A sits in FAILED with an existing object in Storage
        delete_entered = threading.Event()
        delete_release = threading.Event()

        class _PauseFirstDeleteStorage(InMemoryEvidenceStorageAdapter):
            def __init__(self) -> None:
                super().__init__()
                self._paused = False
                self._g = threading.Lock()
                self.deleted_keys: list[str] = []

            def delete_object(self, *, bucket, object_key):
                do_pause = False
                with self._g:
                    if not self._paused and object_key.endswith("image.webp"):
                        self._paused = True
                        do_pause = True
                if do_pause:
                    delete_entered.set()
                    if not delete_release.wait(timeout=15):
                        raise RuntimeError("Stale delete pause timed out")
                self.deleted_keys.append(object_key)
                return super().delete_object(bucket=bucket, object_key=object_key)

        storage = _PauseFirstDeleteStorage()
        svc_t0 = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: now)
        key_a = uuid.uuid4()
        storage.inject_failure("upload_object", StorageUnavailableError("transient upload outage"))
        with pytest.raises(EvidenceStorageUnavailableError):
            svc_t0.upload_citizen_attachment(c1, gid, p_img, idempotency_key=key_a)

        # Simulate ambiguous partial object present for row A
        with SessionLocal() as s:
            att_a = s.scalar(select(GrievanceAttachment).where(GrievanceAttachment.grievance_id == gid))
            assert att_a is not None
            att_a.storage_object_written = True
            att_a_id = att_a.id
            att_a_img_key = att_a.storage_object_key
            att_a_thm_key = att_a.thumbnail_object_key
            s.commit()
        storage._objects[("grievance-evidence", att_a_img_key)] = (p_img.image_bytes, "image/webp", "e1")

        # Worker 1 (cleanup) claims DELETE_PENDING at t1 and stalls inside HTTP DELETE
        t1 = now + timedelta(seconds=130)
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut_cleanup = pool.submit(
                lambda: EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: t1).cleanup_expired_and_failed(
                    confirm_delete=True
                )
            )
            try:
                assert delete_entered.wait(timeout=10)

                # Advance clock past Worker 1's cleanup lease expiry while its HTTP DELETE is STILL in flight!
                t2 = t1 + timedelta(seconds=settings.evidence_processing_lease_seconds + 10)
                svc_t2 = EvidenceService(opener_factory(), storage=storage, settings=settings, clock=lambda: t2)

                # Same-key retry is permanently refused (DELETE_PENDING forbids key reuse even after lease expiry!)
                with pytest.raises(IdempotencyConflictError):
                    svc_t2.upload_citizen_attachment(c1, gid, p_img, idempotency_key=key_a)

                # Replacement upload with fresh Idempotency-Key gets disjoint keys and finalizes LINKED
                rep_b = svc_t2.upload_citizen_attachment(c1, gid, p_img, idempotency_key=uuid.uuid4())
                assert rep_b.attachment.upload_status == AttachmentUploadStatus.LINKED
            finally:
                delete_release.set()

            cleanup_res = fut_cleanup.result(timeout=10)
            assert cleanup_res["deleted_count"] == 1 and cleanup_res["storage_errors"] == 0

        # After Worker 1's delayed DELETE completes, replacement attachment B and both its objects are 100% intact!
        with SessionLocal() as s:
            row_a = s.get(GrievanceAttachment, att_a_id)
            row_b = s.get(GrievanceAttachment, rep_b.attachment.attachment_id)
            assert row_a is not None and row_a.upload_status == AttachmentUploadStatus.DELETED.value
            assert row_a.processing_lease_expires_at is None
            assert row_b is not None and row_b.upload_status == AttachmentUploadStatus.LINKED.value
            assert row_a.storage_object_key != row_b.storage_object_key
            assert row_a.thumbnail_object_key != row_b.thumbnail_object_key
            assert not storage.object_exists(bucket="grievance-evidence", object_key=att_a_img_key)
            assert not storage.object_exists(bucket="grievance-evidence", object_key=att_a_thm_key)
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=row_b.storage_object_key)).hexdigest() == row_b.content_sha256
            assert hashlib.sha256(storage.download_object(bucket="grievance-evidence", object_key=row_b.thumbnail_object_key)).hexdigest() == row_b.thumbnail_sha256
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=row_b.id, event_type=EvidenceAuditEventType.UPLOAD_COMPLETED.value).count() == 1
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=row_b.id, event_type=EvidenceAuditEventType.EVIDENCE_LINKED.value).count() == 1
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=row_b.id, event_type=EvidenceAuditEventType.UPLOAD_FAILED.value).count() == 0
            assert s.query(GrievanceAttachmentAudit).filter_by(attachment_id=row_a.id, event_type=EvidenceAuditEventType.CLEANUP_COMPLETED.value).count() == 1
    finally:
        engine.dispose()
