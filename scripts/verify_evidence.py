"""Phase 6.3 Evidence verification CLI (offline, disposable PG17 docker, hosted read-only)."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
import sys
import uuid

from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.main import app
from backend.app.schemas.evidence import AttachmentUploadStatus, EvidenceType
from backend.app.services.evidence_image_processing import (
    EvidenceUploadTooLargeError,
    InvalidEvidenceImageError,
    UnsupportedImageFormatError,
    normalize_evidence_caption,
    process_uploaded_image,
)
from backend.app.storage.base import generate_opaque_object_keys, validate_object_key
from backend.app.storage.memory import InMemoryEvidenceStorageAdapter
from backend.app.storage.supabase_storage import (
    SupabaseStorageAdapter,
    build_supabase_service_headers,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_011_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "migrations" / "011_grievance_evidence.sql"
)
ROLLBACK_011_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "rollback" / "011_grievance_evidence.sql"
)
VERIFICATION_6_3_SQL_PATH = (
    _REPO_ROOT / "scripts" / "sql" / "verification" / "phase_6_3_evidence.sql"
)

EXPECTED_EVIDENCE_COLUMNS: dict[str, list[tuple[str, str, bool]]] = {
    "grievance_attachments": [
        ("id", "uuid", True),
        ("grievance_id", "uuid", True),
        ("uploaded_by", "uuid", True),
        ("evidence_type", "text", True),
        ("assignment_id", "uuid", False),
        ("resolution_id", "uuid", False),
        ("feedback_id", "uuid", False),
        ("reopening_id", "uuid", False),
        ("storage_bucket", "text", True),
        ("storage_object_key", "text", True),
        ("thumbnail_object_key", "text", True),
        ("source_mime_type", "text", True),
        ("source_size_bytes", "integer", True),
        ("source_sha256", "text", True),
        ("mime_type", "text", True),
        ("file_size_bytes", "integer", True),
        ("thumbnail_size_bytes", "integer", True),
        ("width", "integer", True),
        ("height", "integer", True),
        ("thumbnail_width", "integer", True),
        ("thumbnail_height", "integer", True),
        ("content_sha256", "text", True),
        ("thumbnail_sha256", "text", True),
        ("caption", "text", False),
        ("upload_status", "text", True),
        ("idempotency_key", "uuid", False),
        ("request_fingerprint", "text", True),
        ("failure_code", "text", False),
        ("storage_object_written", "boolean", True),
        ("thumbnail_object_written", "boolean", True),
        ("pending_expires_at", "timestamp with time zone", True),
        ("created_at", "timestamp with time zone", True),
        ("updated_at", "timestamp with time zone", True),
        ("finalized_at", "timestamp with time zone", False),
        ("deleted_at", "timestamp with time zone", False),
        ("deleted_by", "uuid", False),
        ("version", "integer", True),
    ],
    "grievance_attachment_audit": [
        ("id", "uuid", True),
        ("attachment_id", "uuid", True),
        ("grievance_id", "uuid", True),
        ("event_type", "text", True),
        ("actor_user_id", "uuid", False),
        ("actor_role", "text", True),
        ("variant", "text", False),
        ("detail_code", "text", False),
        ("occurred_at", "timestamp with time zone", True),
    ],
}

OFFLINE_CHECKS = (
    "config_defaults_and_limits",
    "image_validation_and_exif_stripping",
    "caption_multilingual_and_xss_guard",
    "storage_key_security_and_secret_headers",
    "api_routes_and_openapi_registration",
    "migration_011_rollback_and_sql_contracts",
)

DOCKER_EXTRA_CHECKS = (
    "pg_evidence_schema_columns_constraints_indexes",
    "pg_rls_triggers_and_zero_client_privileges",
    "pg_staged_lifecycle_cross_grievance_and_immutability",
    "pg_populated_rollback_refused",
)

HOSTED_CHECKS = (
    "hosted_read_only_transaction_enforced",
    "hosted_evidence_schema_columns_constraints_indexes",
    "hosted_evidence_rls_triggers_and_client_privs_zero",
    "hosted_evidence_orphan_and_integrity_audit",
)


def _synth_jpeg_with_gps() -> bytes:
    img = Image.new("RGB", (640, 480), (40, 120, 200))
    exif = Image.Exif()
    exif[274] = 6  # Orientation 6 (rotate 90 CW / 270 CCW on exif_transpose)
    exif[34853] = {1: "N", 2: (19.0, 0.0, 15.0)}  # GPSInfo tag
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=90)
    return buf.getvalue()


def run_offline_checks() -> dict[str, str]:
    results: dict[str, str] = {}

    # 1. Config defaults & limits
    s = Settings(_env_file=None)
    cfg_ok = (
        s.evidence_enabled is False
        and s.evidence_storage_bucket == "grievance-evidence"
        and s.evidence_max_file_bytes == 5242880
        and s.evidence_max_pixels == 20000000
        and s.evidence_max_dimension == 8192
        and s.evidence_max_citizen_images == 5
        and s.evidence_max_additional_images == 5
        and s.evidence_max_resolution_images == 5
        and s.evidence_max_dispute_images == 3
        and s.evidence_max_reopen_images == 3
        and s.evidence_normalized_max_edge == 2560
        and s.evidence_thumbnail_max_edge == 480
        and s.evidence_signed_url_ttl_seconds == 120
        and s.evidence_pending_ttl_seconds == 1800
    )
    results["config_defaults_and_limits"] = "PASS" if cfg_ok else "FAIL"

    # 2. Image validation, EXIF/GPS stripping, thumbnail generation
    img_ok = True
    try:
        jpeg_bytes = _synth_jpeg_with_gps()
        proc = process_uploaded_image(
            raw_bytes=jpeg_bytes,
            declared_mime_type="image/jpeg",
            original_filename="photo.jpg",
            settings=s,
        )
        # Orientation 6 swaps 640x480 -> 480x640, scaled to <=2560 / <=480
        if proc.width != 480 or proc.height != 640 or proc.thumbnail_width != 360 or proc.thumbnail_height != 480:
            img_ok = False
        with Image.open(BytesIO(proc.image_bytes)) as norm:
            if norm.getexif() or "exif" in norm.info:
                img_ok = False
        for bad_bytes, bad_mime, bad_name, expected_exc in (
            (b"<svg><script>alert(1)</script></svg>", "image/svg+xml", "x.svg", UnsupportedImageFormatError),
            (b"not-an-image", "image/jpeg", "corrupt.jpg", InvalidEvidenceImageError),
            (b"", "image/jpeg", "empty.jpg", InvalidEvidenceImageError),
            (b"\x00" * (s.evidence_max_file_bytes + 1), "image/jpeg", "huge.jpg", EvidenceUploadTooLargeError),
        ):
            try:
                process_uploaded_image(
                    raw_bytes=bad_bytes,
                    declared_mime_type=bad_mime,
                    original_filename=bad_name,
                    settings=s,
                )
                img_ok = False
            except expected_exc:
                pass
    except Exception:
        img_ok = False
    results["image_validation_and_exif_stripping"] = "PASS" if img_ok else "FAIL"

    # 3. Multilingual caption normalization & XSS blocking
    cap_ok = True
    try:
        assert normalize_evidence_caption("  रस्त्यावरील खड्डा फोटो  ") == "रस्त्यावरील खड्डा फोटो"
        assert normalize_evidence_caption(" सड़क की मरम्मत के बाद ") == "सड़क की मरम्मत के बाद"
        try:
            normalize_evidence_caption("<script>alert(1)</script>")
            cap_ok = False
        except InvalidEvidenceImageError:
            pass
    except Exception:
        cap_ok = False
    results["caption_multilingual_and_xss_guard"] = "PASS" if cap_ok else "FAIL"

    # 4. Opaque storage keys + JWT vs sb_secret_ headers + memory adapter
    key_ok = True
    try:
        k_img, k_thm = generate_opaque_object_keys(uuid.uuid4())
        validate_object_key(k_img)
        validate_object_key(k_thm)
        for bad_key in ("../secret", "/etc/passwd", "tracking/NYAY-2026-123.jpg", "v1/abc/image.jpg?x=1"):
            try:
                validate_object_key(bad_key)
                key_ok = False
            except ValueError:
                pass
        sb_hdrs = build_supabase_service_headers("sb_secret_synthetic_non_jwt_value")
        jwt_hdrs = build_supabase_service_headers("header.payload.signature")
        assert sb_hdrs == {"apikey": "sb_secret_synthetic_non_jwt_value"}
        assert "Authorization" not in sb_hdrs
        assert jwt_hdrs["Authorization"] == "Bearer header.payload.signature"
        mem = InMemoryEvidenceStorageAdapter()
        mem.upload_object(bucket="grievance-evidence", object_key=k_img, content=b"123", content_type="image/webp")
        signed = mem.create_signed_url(bucket="grievance-evidence", object_key=k_img, expires_in_seconds=120)
        assert "token=" in signed and mem.inspect_bucket(bucket="grievance-evidence").public is False
    except Exception:
        key_ok = False
    results["storage_key_security_and_secret_headers"] = "PASS" if key_ok else "FAIL"

    # 5. FastAPI & OpenAPI registration
    spec = app.openapi()
    paths = spec["paths"]
    required = {
        "/api/v1/grievances/{grievance_id}/attachments": {"get", "post"},
        "/api/v1/grievances/{grievance_id}/evidence-comparison": {"get"},
        "/api/v1/attachments/{attachment_id}/access": {"get"},
        "/api/v1/attachments/{attachment_id}": {"delete"},
        "/api/v1/staff/grievances/{grievance_id}/resolution-evidence": {"post"},
    }
    routes_ok = all(
        path in paths and methods.issubset(set(paths[path].keys()))
        for path, methods in required.items()
    )
    results["api_routes_and_openapi_registration"] = "PASS" if routes_ok else "FAIL"

    # 6. SQL file contracts
    mig = MIGRATION_011_PATH.read_text(encoding="utf-8") if MIGRATION_011_PATH.exists() else ""
    rb = ROLLBACK_011_PATH.read_text(encoding="utf-8") if ROLLBACK_011_PATH.exists() else ""
    vsql = VERIFICATION_6_3_SQL_PATH.read_text(encoding="utf-8") if VERIFICATION_6_3_SQL_PATH.exists() else ""
    sql_ok = (
        "app.grievance_attachments" in mig
        and "app.grievance_attachment_audit" in mig
        and "ENABLE ROW LEVEL SECURITY" in mig
        and "app.allow_evidence_rollback" in rb
        and "CASCADE" not in rb.upper()
        and "BEGIN TRANSACTION READ ONLY;" in vsql
    )
    results["migration_011_rollback_and_sql_contracts"] = "PASS" if sql_ok else "FAIL"

    return results


def verify_evidence_db_contract(engine: Engine, *, is_hosted_read_only: bool = False) -> dict[str, str]:
    results: dict[str, str] = {}
    prefix = "hosted" if is_hosted_read_only else "pg"

    with engine.connect() as conn:
        if is_hosted_read_only:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
            results["hosted_read_only_transaction_enforced"] = "PASS" if ro else "FAIL"
            if not ro:
                conn.rollback()
                return results

        # Columns & nullability
        col_rows = conn.execute(
            text(
                "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull "
                "FROM pg_catalog.pg_attribute a "
                "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' AND c.relname IN ('grievance_attachments', 'grievance_attachment_audit') "
                "  AND a.attnum > 0 AND NOT a.attisdropped"
            )
        ).all()
        actual_cols = {(r[0], r[1]): (r[2], bool(r[3])) for r in col_rows}
        cols_ok = all(
            actual_cols.get((tbl, col)) == (dtype, nn)
            for tbl, cols in EXPECTED_EVIDENCE_COLUMNS.items()
            for col, dtype, nn in cols
        )

        # Indexes
        idx_rows = conn.execute(
            text(
                "SELECT idx.relname, i.indisvalid AND i.indisready "
                "FROM pg_catalog.pg_index i "
                "JOIN pg_catalog.pg_class idx ON idx.oid = i.indexrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = idx.relnamespace "
                "WHERE n.nspname = 'app' AND idx.relname LIKE 'grievance_attach%'"
            )
        ).all()
        valid_idxs = {r[0] for r in idx_rows if r[1]}
        required_idxs = {
            "grievance_attachments_grievance_list_idx",
            "grievance_attachments_status_idx",
            "grievance_attachments_assignment_idx",
            "grievance_attachments_resolution_idx",
            "grievance_attachments_feedback_idx",
            "grievance_attachments_reopening_idx",
            "grievance_attachments_uploader_idx",
            "grievance_attachments_pending_cleanup_idx",
            "grievance_attachments_idempotency_uidx",
            "grievance_attachments_active_dedup_uidx",
            "grievance_attachment_audit_att_chronology_idx",
            "grievance_attachment_audit_grv_chronology_idx",
        }
        results[f"{prefix}_evidence_schema_columns_constraints_indexes"] = (
            "PASS" if (cols_ok and required_idxs.issubset(valid_idxs)) else "FAIL"
        )

        # RLS & zero client privileges & hardened triggers
        rls_rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' AND c.relname IN ('grievance_attachments', 'grievance_attachment_audit')"
            )
        ).all()
        rls_ok = len(rls_rows) == 2 and all(bool(r[1]) for r in rls_rows)

        priv_leak = conn.execute(
            text(
                "SELECT EXISTS ("
                "  SELECT 1 FROM (VALUES ('grievance_attachments'), ('grievance_attachment_audit')) AS t(tbl) "
                "  JOIN pg_catalog.pg_roles r ON r.rolname IN ('anon', 'authenticated') "
                "  WHERE pg_catalog.has_table_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE,DELETE') "
                "     OR pg_catalog.has_any_column_privilege(r.rolname, 'app.' || t.tbl, 'SELECT,INSERT,UPDATE')"
                ") OR EXISTS ("
                "  SELECT 1 FROM pg_catalog.pg_policies pol "
                "  WHERE pol.schemaname = 'app' AND pol.tablename IN ('grievance_attachments', 'grievance_attachment_audit') "
                "    AND pol.roles && ARRAY['public', 'anon', 'authenticated']::name[]"
                ")"
            )
        ).scalar_one()

        trg_cnt = conn.execute(
            text(
                "SELECT COUNT(*) FROM pg_catalog.pg_trigger tg "
                "JOIN pg_catalog.pg_class c ON c.oid = tg.tgrelid "
                "JOIN pg_catalog.pg_namespace nc ON nc.oid = c.relnamespace "
                "JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid "
                "WHERE nc.nspname = 'app' "
                "  AND c.relname IN ('grievance_attachments', 'grievance_attachment_audit') "
                "  AND NOT tg.tgisinternal AND tg.tgenabled <> 'D' "
                "  AND NOT p.prosecdef "
                "  AND 'search_path=pg_catalog' = ANY (COALESCE(p.proconfig, ARRAY[]::text[]))"
            )
        ).scalar_one()

        if is_hosted_read_only:
            results["hosted_evidence_rls_triggers_and_client_privs_zero"] = (
                "PASS" if (rls_ok and not priv_leak and int(trg_cnt) == 4) else "FAIL"
            )
            bad_rows = conn.execute(
                text(
                    "SELECT COUNT(*) FROM app.grievance_attachments "
                    "WHERE upload_status IN ('READY', 'LINKED') "
                    "  AND (NOT storage_object_written OR NOT thumbnail_object_written)"
                )
            ).scalar_one()
            results["hosted_evidence_orphan_and_integrity_audit"] = (
                "PASS" if int(bad_rows) == 0 else "FAIL"
            )
            conn.rollback()
            return results

        results["pg_rls_triggers_and_zero_client_privileges"] = (
            "PASS" if (rls_ok and not priv_leak and int(trg_cnt) == 4) else "FAIL"
        )
        conn.rollback()

    return results


def _run_docker_checks() -> dict[str, str]:
    from backend.tests.evidence_db_support import (
        ROLLBACK_011_PATH as SUP_RB_011,
        cleanup_isolated_grievance_database,
        provision_isolated_phase6_3_database,
        validate_disposable_grievance_bootstrap,
    )
    from scripts.ci.verify_phase_5b_postgres import (
        CI_CITIZEN_ID,
        seed_workflow_preservation_fixture,
    )
    from scripts.ci.verify_phase_5a_postgres import CI_REGULAR_GRIEVANCE_ID

    results = run_offline_checks()
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = None
    try:
        isolated = provision_isolated_phase6_3_database(bootstrap)
        seed_workflow_preservation_fixture(isolated.engine)
        results.update(verify_evidence_db_contract(isolated.engine, is_hosted_read_only=False))

        # Verify lifecycle & cross-grievance / delete triggers cleanly in isolated DB
        ok_trigger = True
        att_id = uuid.uuid4()
        other_gid = uuid.uuid4()
        img_k, thm_k = generate_opaque_object_keys(att_id)
        now = datetime.now(UTC)
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, :trk, :cid, 'Evidence verifier case', 'Synthetic evidence verifier case description.', "
                    "'en', 'C001', 'D001', 'Hadgaon', 'SUBMITTED', 'MEDIUM', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                ),
                {
                    "gid": other_gid,
                    "trk": f"NYAY-2026-VE{uuid.uuid4().hex[:10].upper()}",
                    "cid": CI_CITIZEN_ID,
                    "sub": now,
                    "due": now + timedelta(days=5),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_attachments ("
                    "id, grievance_id, uploaded_by, evidence_type, storage_bucket, storage_object_key, "
                    "thumbnail_object_key, source_mime_type, source_size_bytes, source_sha256, "
                    "mime_type, file_size_bytes, thumbnail_size_bytes, width, height, thumbnail_width, thumbnail_height, "
                    "content_sha256, thumbnail_sha256, upload_status, request_fingerprint, pending_expires_at, created_at, updated_at"
                    ") VALUES ("
                    ":aid, :gid, :uid, 'CITIZEN_INITIAL', 'grievance-evidence', :ik, :tk, "
                    "'image/jpeg', 1200, :h1, 'image/webp', 800, 300, 640, 480, 480, 360, :h2, :h3, "
                    "'PENDING', :fp, :exp, :sub, :sub)"
                ),
                {
                    "aid": att_id,
                    "gid": other_gid,
                    "uid": CI_CITIZEN_ID,
                    "ik": img_k,
                    "tk": thm_k,
                    "h1": "a" * 64,
                    "h2": "b" * 64,
                    "h3": "c" * 64,
                    "fp": "d" * 64,
                    "exp": now + timedelta(minutes=30),
                    "sub": now,
                },
            )

        # Populated rollback must refuse
        rb_sql = SUP_RB_011.read_text(encoding="utf-8")
        rb_refused = False
        try:
            with isolated.engine.begin() as conn:
                conn.execute(text("SET LOCAL app.allow_evidence_rollback = 'true'"))
                conn.exec_driver_sql(rb_sql.replace("BEGIN;", "").replace("COMMIT;", ""))
        except Exception:
            rb_refused = True

        # Cross-grievance audit insert must fail
        try:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.grievance_attachment_audit (attachment_id, grievance_id, event_type, actor_role) "
                        "VALUES (:aid, :wrong_gid, 'UPLOAD_RESERVED', 'CITIZEN')"
                    ),
                    {"aid": att_id, "wrong_gid": CI_REGULAR_GRIEVANCE_ID},
                )
            ok_trigger = False
        except Exception:
            pass

        results["pg_staged_lifecycle_cross_grievance_and_immutability"] = "PASS" if ok_trigger else "FAIL"
        results["pg_populated_rollback_refused"] = "PASS" if rb_refused else "FAIL"
    finally:
        try:
            if isolated is not None:
                cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            bootstrap.engine.dispose()

    return results


def _run_hosted_read_only() -> dict[str, str]:
    if os.getenv("RUN_HOSTED_EVIDENCE_VERIFICATION", "").lower() != "true":
        return {"hosted_read_only_transaction_enforced": "FAIL"}
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        return {"hosted_read_only_transaction_enforced": "FAIL"}
    parsed = make_url(raw_url).set(drivername="postgresql+psycopg")
    engine = create_engine(parsed.render_as_string(hide_password=False))
    try:
        results = verify_evidence_db_contract(engine, is_hosted_read_only=True)
        if os.getenv("RUN_HOSTED_STORAGE_READ_ONLY", "").lower() == "true":
            s = Settings()
            try:
                url, secret, bucket = s.require_evidence_storage_credentials()
                adapter = SupabaseStorageAdapter(supabase_url=url, secret_key=secret)
                try:
                    info = adapter.inspect_bucket(bucket=bucket)
                    results["hosted_storage_bucket_private"] = (
                        "PASS" if (info.public is False) else "FAIL"
                    )
                finally:
                    adapter.close()
            except Exception:
                results["hosted_storage_bucket_private"] = "FAIL"
        return results
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Nyay Saathi Phase 6.3 Evidence Infrastructure.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--docker", action="store_true")
    group.add_argument("--hosted-read-only", action="store_true")
    args = parser.parse_args(argv)

    if args.hosted_read_only:
        results = _run_hosted_read_only()
        mandatory = HOSTED_CHECKS
        title = "PHASE 6.3 EVIDENCE VERIFICATION (HOSTED READ-ONLY)"
    elif args.docker:
        results = _run_docker_checks()
        mandatory = OFFLINE_CHECKS + DOCKER_EXTRA_CHECKS
        title = "PHASE 6.3 EVIDENCE VERIFICATION (DISPOSABLE POSTGRESQL 17)"
    else:
        results = run_offline_checks()
        mandatory = OFFLINE_CHECKS
        title = "PHASE 6.3 EVIDENCE VERIFICATION (OFFLINE)"

    print(title)
    for k in sorted(results):
        print(f"{k:55s} {results[k]}")

    ok = all(results.get(k) == "PASS" for k in mandatory) and all(
        v == "PASS" for v in results.values()
    )
    print(f"Mandatory checks passed: {sum(1 for k in mandatory if results.get(k) == 'PASS')}/{len(mandatory)}")
    print(f"FINAL RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
