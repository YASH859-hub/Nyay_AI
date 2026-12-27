"""Real isolated Supabase Storage integration tests (local supabase start stack only)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
from io import BytesIO
import os
import time
from urllib.parse import urlsplit
import uuid

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db, get_writable_db
from backend.app.api.v1 import evidence as evidence_api_mod
from backend.app.core.config import Settings
from backend.app.main import app
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.evidence import AttachmentUploadStatus
from backend.app.schemas.grievance_workflow import GrievanceAssignRequest, GrievanceResolveRequest, GrievanceStartWorkRequest
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.repositories import CategoryRepository, DepartmentRepository, GrievanceRepository, GrievanceWorkflowRepository
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.storage.base import generate_opaque_object_keys
from backend.app.storage.exceptions import StorageConflictError, StorageObjectNotFoundError
from backend.app.storage.supabase_storage import SupabaseStorageAdapter

pytestmark = pytest.mark.integration

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _require_isolated_local_storage_env() -> tuple[str, str, str, str, str]:
    if os.getenv("RUN_REAL_STORAGE_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_REAL_STORAGE_TESTS=true to run isolated Supabase Storage integration tests.")
    storage_url = os.getenv("TEST_STORAGE_URL", "").strip()
    secret_key = os.getenv("TEST_STORAGE_SECRET_KEY", "").strip()
    anon_key = os.getenv("TEST_STORAGE_ANON_KEY", "").strip()
    db_url = os.getenv("TEST_STORAGE_DATABASE_URL", "").strip()
    bucket = os.getenv("TEST_STORAGE_BUCKET", "grievance-evidence-ci").strip()
    if not storage_url or not secret_key or not anon_key or not db_url:
        raise RuntimeError("Real isolated Storage CI variables are incomplete.")
    parsed_s = urlsplit(storage_url)
    parsed_d = urlsplit(db_url)
    if (parsed_s.hostname or "").casefold() not in _LOCAL_HOSTS or (parsed_d.hostname or "").casefold() not in _LOCAL_HOSTS:
        raise RuntimeError("Refusing non-local Storage or DB target for real Storage integration test.")
    return storage_url.rstrip("/"), secret_key, anon_key, db_url, bucket


def _ensure_private_bucket(adapter: SupabaseStorageAdapter, storage_url: str, secret_key: str, bucket: str) -> None:
    hdrs = {"apikey": secret_key, "Authorization": f"Bearer {secret_key}", "Content-Type": "application/json"}
    with httpx.Client(timeout=10.0) as client:
        resp = client.get(f"{storage_url}/storage/v1/bucket/{bucket}", headers=hdrs)
        if resp.status_code == 404 or (resp.status_code == 400 and "not found" in resp.text.lower()):
            cr = client.post(
                f"{storage_url}/storage/v1/bucket",
                headers=hdrs,
                json={
                    "id": bucket,
                    "name": bucket,
                    "public": False,
                    "file_size_limit": 5242880,
                    "allowed_mime_types": ["image/jpeg", "image/png", "image/webp"],
                },
            )
            assert cr.status_code in (200, 201), f"Failed creating local bucket: {cr.text}"


def _webp_bytes(color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (320, 240), color)
    buf = BytesIO()
    img.save(buf, format="WEBP", quality=85)
    return buf.getvalue()


def _jpg_bytes(color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (400, 300), color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def test_real_isolated_supabase_storage_api_security_expiry_and_fastapi_e2e(monkeypatch) -> None:
    storage_url, secret_key, anon_key, db_url, bucket = _require_isolated_local_storage_env()
    adapter = SupabaseStorageAdapter(supabase_url=storage_url, secret_key=secret_key)
    uploaded_keys: list[str] = []

    try:
        _ensure_private_bucket(adapter, storage_url, secret_key, bucket)
        binfo = adapter.inspect_bucket(bucket=bucket)
        assert binfo.public is False
        assert binfo.file_size_limit == 5242880
        assert set(binfo.allowed_mime_types) == {"image/jpeg", "image/png", "image/webp"}

        # 1. Upload image + thumbnail & verify sha256 download
        att_id = uuid.uuid4()
        img_k, thm_k = generate_opaque_object_keys(att_id)
        img_bytes = _webp_bytes((15, 110, 210))
        thm_bytes = _webp_bytes((15, 110, 210))

        adapter.upload_object(bucket=bucket, object_key=img_k, content=img_bytes, content_type="image/webp")
        uploaded_keys.append(img_k)
        adapter.upload_object(bucket=bucket, object_key=thm_k, content=thm_bytes, content_type="image/webp")
        uploaded_keys.append(thm_k)

        assert hashlib.sha256(adapter.download_object(bucket=bucket, object_key=img_k)).hexdigest() == hashlib.sha256(img_bytes).hexdigest()
        assert hashlib.sha256(adapter.download_object(bucket=bucket, object_key=thm_k)).hexdigest() == hashlib.sha256(thm_bytes).hexdigest()

        # 2. Overwrite protection
        with pytest.raises(StorageConflictError):
            adapter.upload_object(bucket=bucket, object_key=img_k, content=img_bytes, content_type="image/webp", upsert=False)

        # 3. Anonymous & unprivileged direct access denied
        with httpx.Client(timeout=10.0) as http:
            r_pub = http.get(f"{storage_url}/storage/v1/object/public/{bucket}/{img_k}")
            assert r_pub.status_code in (400, 401, 403, 404)
            r_anon = http.get(
                f"{storage_url}/storage/v1/object/authenticated/{bucket}/{img_k}",
                headers={"apikey": anon_key, "Authorization": f"Bearer {anon_key}"},
            )
            assert r_anon.status_code in (400, 401, 403)

            # 4. Signed URL fetch + short TTL expiration check
            signed_120 = adapter.create_signed_url(bucket=bucket, object_key=img_k, expires_in_seconds=120)
            r_signed = http.get(signed_120)
            assert r_signed.status_code == 200
            assert hashlib.sha256(r_signed.content).hexdigest() == hashlib.sha256(img_bytes).hexdigest()

            signed_short = adapter.create_signed_url(bucket=bucket, object_key=img_k, expires_in_seconds=1)
            time.sleep(2.2)
            r_exp = http.get(signed_short)
            assert r_exp.status_code in (400, 401, 403, 404)

        # 5. Authorized deletion makes object unavailable
        assert adapter.delete_object(bucket=bucket, object_key=img_k) is True
        assert adapter.delete_object(bucket=bucket, object_key=thm_k) is True
        assert adapter.object_exists(bucket=bucket, object_key=img_k) is False
        with pytest.raises(StorageObjectNotFoundError):
            adapter.download_object(bucket=bucket, object_key=img_k)

        # 6. Authenticated FastAPI + real local PostgreSQL + real local Storage E2E lifecycle
        engine = create_engine(db_url, pool_pre_ping=True)
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

        citizen_id = uuid.uuid4()
        officer_id = uuid.uuid4()
        supervisor_id = uuid.uuid4()
        sup_mem = uuid.uuid4()
        off_mem = uuid.uuid4()
        gid = uuid.uuid4()
        now = datetime.now(UTC)

        with engine.begin() as conn:
            for uid, role, name in (
                (citizen_id, "CITIZEN", "RealStorage Citizen"),
                (officer_id, "STAFF", "RealStorage Officer"),
                (supervisor_id, "STAFF", "RealStorage Supervisor"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO auth.users (id, email, raw_user_meta_data, created_at) "
                        "VALUES (:uid, :em, '{}'::jsonb, now()) ON CONFLICT DO NOTHING"
                    ),
                    {"uid": uid, "em": f"{uid.hex[:8]}@example.invalid"},
                )
                conn.execute(
                    text(
                        "INSERT INTO app.profiles (id, display_name, taluka_name, preferred_language, platform_role, is_active) "
                        "VALUES (:uid, :nm, 'Hadgaon', 'en', :rol, true) "
                        "ON CONFLICT (id) DO UPDATE SET platform_role = :rol, is_active = true"
                    ),
                    {"uid": uid, "nm": name, "rol": role},
                )
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships (id, user_id, department_id, department_role, is_active) "
                    "VALUES (:m1, :u1, 'D001', 'SUPERVISOR', true), (:m2, :u2, 'D001', 'OFFICER', true)"
                ),
                {"m1": sup_mem, "u1": supervisor_id, "m2": off_mem, "u2": officer_id},
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, :trk, :cid, 'Real Storage CI E2E', 'Testing real PostgreSQL and Supabase Storage together.', "
                    "'en', 'C001', 'D001', 'Hadgaon', 'SUBMITTED', 'HIGH', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                ),
                {
                    "gid": gid,
                    "trk": f"NYAY-2026-ST{uuid.uuid4().hex[:10].upper()}",
                    "cid": citizen_id,
                    "due": now + timedelta(days=5),
                    "sub": now,
                },
            )

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id, platform_role=PlatformRole.CITIZEN, is_active=True, preferred_language=PreferredLanguage.ENGLISH, department_memberships=()
        )
        sup_ctx = AuthenticatedUserContext(
            user_id=supervisor_id, platform_role=PlatformRole.STAFF, is_active=True, preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.SUPERVISOR),),
        )
        off_ctx = AuthenticatedUserContext(
            user_id=officer_id, platform_role=PlatformRole.STAFF, is_active=True, preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
        )

        settings = Settings(
            _env_file=None,
            evidence_enabled=True,
            evidence_storage_bucket=bucket,
            supabase_url=storage_url,
            supabase_secret_key=secret_key,
        )

        def _override_db():
            s = SessionLocal()
            try:
                yield s
            except BaseException:
                s.rollback()
                raise
            finally:
                s.close()

        app.dependency_overrides[get_current_user] = lambda: citizen_ctx
        app.dependency_overrides[get_writable_db] = _override_db
        app.dependency_overrides[get_reference_db] = _override_db
        app.dependency_overrides[evidence_api_mod.get_evidence_storage] = lambda: adapter
        monkeypatch.setattr(evidence_api_mod, "get_settings", lambda: settings)

        try:
            with TestClient(app) as client:
                up = client.post(
                    f"/api/v1/grievances/{gid}/attachments",
                    headers={"Idempotency-Key": str(uuid.uuid4())},
                    data={"caption": "Real Storage pothole"},
                    files={"file": ("e2e.jpg", _jpg_bytes((200, 60, 40)), "image/jpeg")},
                )
                assert up.status_code == 201
                att_c_id = uuid.UUID(up.json()["attachment_id"])

                acc = client.get(f"/api/v1/attachments/{att_c_id}/access", params={"variant": "full"})
                assert acc.status_code == 200
                signed_url = acc.json()["access_url"]
                assert httpx.get(signed_url, timeout=10.0).status_code == 200

                # Officer resolves with resolution evidence uploaded to real Storage
                with SessionLocal() as s:
                    wf = GrievanceWorkflowService(GrievanceWorkflowRepository(s), GrievanceRepository(s), CategoryRepository(s), DepartmentRepository(s))
                    wf.assign_grievance(sup_ctx, gid, GrievanceAssignRequest(officer_membership_id=off_mem, expected_version=1), idempotency_key=uuid.uuid4())
                    wf.start_work(off_ctx, gid, GrievanceStartWorkRequest(expected_version=2), idempotency_key=uuid.uuid4())

                app.dependency_overrides[get_current_user] = lambda: off_ctx
                up_off = client.post(
                    f"/api/v1/staff/grievances/{gid}/resolution-evidence",
                    headers={"Idempotency-Key": str(uuid.uuid4())},
                    data={"expected_version": "3", "caption": "Real Storage repaired"},
                    files={"file": ("done.jpg", _jpg_bytes((40, 200, 80)), "image/jpeg")},
                )
                assert up_off.status_code == 201
                res_att_id = uuid.UUID(up_off.json()["attachment_id"])

                with SessionLocal() as s:
                    wf = GrievanceWorkflowService(GrievanceWorkflowRepository(s), GrievanceRepository(s), CategoryRepository(s), DepartmentRepository(s))
                    res_out = wf.resolve_grievance(
                        off_ctx,
                        gid,
                        GrievanceResolveRequest(
                            expected_version=3,
                            public_resolution_summary="Road repaired with real Storage proof verified.",
                            resolution_attachment_ids=[res_att_id],
                        ),
                        idempotency_key=uuid.uuid4(),
                    )
                    assert res_out.status.value == "RESOLVED"

                app.dependency_overrides[get_current_user] = lambda: citizen_ctx
                comp = client.get(f"/api/v1/grievances/{gid}/evidence-comparison")
                assert comp.status_code == 200
                comp_json = comp.json()
                assert len(comp_json["original_evidence"]) == 1
                assert len(comp_json["resolution_cycles"][0]["resolution_evidence"]) == 1
        finally:
            app.dependency_overrides.clear()
            with engine.connect() as conn:
                keys = conn.execute(
                    text("SELECT storage_object_key, thumbnail_object_key FROM app.grievance_attachments WHERE grievance_id = :gid"),
                    {"gid": gid},
                ).all()
                for ik, tk in keys:
                    uploaded_keys.extend([ik, tk])
            engine.dispose()
    finally:
        for k in uploaded_keys:
            try:
                adapter.delete_object(bucket=bucket, object_key=k)
            except Exception:
                pass
        adapter.close()
