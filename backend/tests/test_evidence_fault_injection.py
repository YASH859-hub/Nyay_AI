"""Live PostgreSQL 17 fault-injection tests for Migration 011 schema, RLS & trigger contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os
import uuid

import pytest
from sqlalchemy import text

from backend.app.storage.base import generate_opaque_object_keys
from backend.tests.evidence_db_support import (
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_3_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5a_postgres import CI_CITIZEN_ID
from scripts.ci.verify_phase_5b_postgres import (
    CI_WORKFLOW_GRIEVANCE_ID,
    seed_workflow_preservation_fixture,
)
from scripts.verify_evidence import verify_evidence_db_contract

pytestmark = pytest.mark.integration


def _open_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true for PostgreSQL fault-injection tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = None
    try:
        isolated = provision_isolated_phase6_3_database(bootstrap)
        seed_workflow_preservation_fixture(isolated.engine)
        return bootstrap, isolated
    except BaseException:
        try:
            if isolated is not None:
                cleanup_isolated_grievance_database(bootstrap, isolated)
        finally:
            bootstrap.engine.dispose()
        raise


def test_fault_rls_disabled_client_grants_and_index_drift_detected() -> None:
    bootstrap, isolated = _open_db()
    primary_exc: BaseException | None = None
    try:
        base = verify_evidence_db_contract(isolated.engine)
        assert base["pg_rls_triggers_and_zero_client_privileges"] == "PASS"
        assert base["pg_evidence_schema_columns_constraints_indexes"] == "PASS"

        # 1. Disabled RLS
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DISABLE ROW LEVEL SECURITY"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments ENABLE ROW LEVEL SECURITY"))

        # 2. Unauthorized anon table grant & authenticated column grant
        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT USAGE ON SCHEMA app TO anon, authenticated"))
            conn.execute(text("GRANT SELECT ON TABLE app.grievance_attachments TO anon"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON TABLE app.grievance_attachments FROM anon"))
                conn.execute(text("REVOKE USAGE ON SCHEMA app FROM anon"))

        with isolated.engine.begin() as conn:
            conn.execute(text("GRANT SELECT (storage_object_key) ON TABLE app.grievance_attachments TO authenticated"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("REVOKE ALL ON TABLE app.grievance_attachments FROM authenticated"))
                conn.execute(text("REVOKE USAGE ON SCHEMA app FROM authenticated"))

        # 3. Missing index detected
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP INDEX app.grievance_attachments_pending_cleanup_idx"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS grievance_attachments_pending_cleanup_idx "
                        "ON app.grievance_attachments (pending_expires_at, id) "
                        "WHERE upload_status IN ('PENDING', 'FAILED', 'EXPIRED', 'DELETE_PENDING')"
                    )
                )

        # 4. Weakened same-named CHECK constraints & FIX-05 semantic mutations (grouping, literal case, regex, bounds, permissive OR, valid redundant parens)
        from pathlib import Path
        import tempfile
        from scripts.ci.verify_phase_6_3_postgres import evaluate_evidence_sql_file

        sql_audit_path = Path(__file__).resolve().parents[2] / "scripts" / "sql" / "verification" / "phase_6_3_evidence.sql"

        def _assert_sql_audit_fails() -> None:
            with tempfile.TemporaryDirectory() as td:
                rc = evaluate_evidence_sql_file(isolated.engine, sql_audit_path, Path(td) / "audit.json")
                assert rc != 0

        def _assert_sql_audit_passes() -> None:
            with tempfile.TemporaryDirectory() as td:
                rc = evaluate_evidence_sql_file(isolated.engine, sql_audit_path, Path(td) / "audit.json")
                assert rc == 0

        # 4a. Permissive OR preserving numeric literal 5242880
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
            conn.execute(text("ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK (file_size_bytes > 0 OR file_size_bytes <= 5242880)"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
            _assert_sql_audit_fails()
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
                conn.execute(text("ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)"))

        # 4a-ii. Additional permissive OR clause & inclusive/exclusive boundary drift
        for bad_fs_expr in (
            "(file_size_bytes > 0 AND file_size_bytes <= 5242880) OR file_size_bytes = 99999999",
            "file_size_bytes >= 0 AND file_size_bytes < 5242880",
        ):
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
                conn.execute(text(f"ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK ({bad_fs_expr})"))
            try:
                assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
                _assert_sql_audit_fails()
            finally:
                with isolated.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
                    conn.execute(text("ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)"))

        # 4a-iii. Valid redundant parentheses MUST PASS both Python AST and SQL audit
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
            conn.execute(text("ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK ((((file_size_bytes > 0) AND (file_size_bytes <= 5242880))))"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "PASS"
            _assert_sql_audit_passes()
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_file_size_check"))
                conn.execute(text("ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_file_size_check CHECK (file_size_bytes > 0 AND file_size_bytes <= 5242880)"))

        # 4a-iv. FIX-05 weaker boolean grouping (dropped parens around OR inside AND) MUST FAIL
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_timestamps_check"))
            conn.execute(
                text(
                    "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_timestamps_check "
                    "CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))"
                )
            )
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
            _assert_sql_audit_fails()
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_timestamps_check"))
                conn.execute(
                    text(
                        "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_timestamps_check "
                        "CHECK (updated_at >= created_at AND pending_expires_at >= created_at AND (processing_lease_expires_at IS NULL OR processing_lease_expires_at >= created_at) AND (finalized_at IS NULL OR finalized_at >= created_at) AND (deleted_at IS NULL OR deleted_at >= created_at))"
                    )
                )

        assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "PASS"
        _assert_sql_audit_passes()

        # 4a-v. FIX-05 altered quoted literal case MUST FAIL
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_status_check"))
            conn.execute(
                text(
                    "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_status_check "
                    "CHECK (upload_status IN ('PENDING', 'READY', 'linked', 'FAILED', 'DELETE_PENDING', 'DELETED', 'EXPIRED'))"
                )
            )
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
            _assert_sql_audit_fails()
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_status_check"))
                conn.execute(
                    text(
                        "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_status_check "
                        "CHECK (upload_status IN ('PENDING', 'READY', 'LINKED', 'FAILED', 'DELETE_PENDING', 'DELETED', 'EXPIRED'))"
                    )
                )

        assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "PASS"
        _assert_sql_audit_passes()

        # 4a-vi. FIX-05 altered regex case class MUST FAIL
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_content_sha256_check"))
            conn.execute(
                text(
                    "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_content_sha256_check "
                    "CHECK (content_sha256 ~ '^[0-9A-F]{64}$')"
                )
            )
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
            _assert_sql_audit_fails()
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments DROP CONSTRAINT grievance_attachments_content_sha256_check"))
                conn.execute(
                    text(
                        "ALTER TABLE app.grievance_attachments ADD CONSTRAINT grievance_attachments_content_sha256_check "
                        "CHECK (content_sha256 ~ '^[0-9a-f]{64}$')"
                    )
                )

        # 4a-vii. FIX-05 weakened index predicate grouping / lowercase literal MUST FAIL
        for bad_pred in ("upload_status = 'ready'", "upload_status = 'READY' OR upload_status = 'PENDING'"):
            with isolated.engine.begin() as conn:
                conn.execute(text("DROP INDEX app.grievance_attachments_ready_cleanup_idx"))
                conn.execute(
                    text(
                        f"CREATE INDEX grievance_attachments_ready_cleanup_idx "
                        f"ON app.grievance_attachments (finalized_at, id) WHERE {bad_pred}"
                    )
                )
            try:
                assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
                _assert_sql_audit_fails()
            finally:
                with isolated.engine.begin() as conn:
                    conn.execute(text("DROP INDEX app.grievance_attachments_ready_cleanup_idx"))
                    conn.execute(
                        text(
                            "CREATE INDEX grievance_attachments_ready_cleanup_idx "
                            "ON app.grievance_attachments (finalized_at, id) WHERE upload_status = 'READY'"
                        )
                    )

        # 4b. Same-named FK pointing to wrong target table or wrong ON DELETE action detected
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachment_audit DROP CONSTRAINT grievance_attachment_audit_actor_user_id_fkey"))
            conn.execute(
                text(
                    "ALTER TABLE app.grievance_attachment_audit "
                    "ADD CONSTRAINT grievance_attachment_audit_actor_user_id_fkey "
                    "FOREIGN KEY (actor_user_id) REFERENCES app.grievances(id) ON DELETE RESTRICT"
                )
            )
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachment_audit DROP CONSTRAINT grievance_attachment_audit_actor_user_id_fkey"))
                conn.execute(
                    text(
                        "ALTER TABLE app.grievance_attachment_audit "
                        "ADD CONSTRAINT grievance_attachment_audit_actor_user_id_fkey "
                        "FOREIGN KEY (actor_user_id) REFERENCES app.profiles(id) ON DELETE RESTRICT ON UPDATE NO ACTION"
                    )
                )

        # 5. Dropped/recreated weaker same-named unique index (non-unique OR swapped key order) detected
        with isolated.engine.begin() as conn:
            conn.execute(text("DROP INDEX app.grievance_attachments_idempotency_uidx"))
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX grievance_attachments_idempotency_uidx "
                    "ON app.grievance_attachments (idempotency_key, uploaded_by) "
                    "WHERE idempotency_key IS NOT NULL"
                )
            )
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("DROP INDEX app.grievance_attachments_idempotency_uidx"))
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX grievance_attachments_idempotency_uidx "
                        "ON app.grievance_attachments (uploaded_by, idempotency_key) "
                        "WHERE idempotency_key IS NOT NULL"
                    )
                )

        # 6. Disabled trigger AND replica-only trigger (ENABLE REPLICA TRIGGER) detected
        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments DISABLE TRIGGER trg_grievance_attachments_prevent_delete"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments ENABLE TRIGGER trg_grievance_attachments_prevent_delete"))

        with isolated.engine.begin() as conn:
            conn.execute(text("ALTER TABLE app.grievance_attachments ENABLE REPLICA TRIGGER trg_grievance_attachments_prevent_delete"))
        try:
            assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
        finally:
            with isolated.engine.begin() as conn:
                conn.execute(text("ALTER TABLE app.grievance_attachments ENABLE TRIGGER trg_grievance_attachments_prevent_delete"))

        # 7. PUBLIC grant and TRUNCATE/TRIGGER/REFERENCES grants detected
        for grant_sql, revoke_sql in (
            ("GRANT SELECT ON TABLE app.grievance_attachments TO PUBLIC", "REVOKE ALL ON TABLE app.grievance_attachments FROM PUBLIC"),
            ("GRANT TRUNCATE ON TABLE app.grievance_attachments TO anon", "REVOKE ALL ON TABLE app.grievance_attachments FROM anon"),
            ("GRANT REFERENCES ON TABLE app.grievance_attachment_audit TO authenticated", "REVOKE ALL ON TABLE app.grievance_attachment_audit FROM authenticated"),
        ):
            with isolated.engine.begin() as conn:
                conn.execute(text(grant_sql))
            try:
                assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "FAIL"
            finally:
                with isolated.engine.begin() as conn:
                    conn.execute(text(revoke_sql))

        assert verify_evidence_db_contract(isolated.engine)["pg_rls_triggers_and_zero_client_privileges"] == "PASS"
        assert verify_evidence_db_contract(isolated.engine)["pg_evidence_schema_columns_constraints_indexes"] == "PASS"
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        except BaseException:
            if primary_exc is None:
                raise
        finally:
            bootstrap.engine.dispose()


def test_fault_cross_grievance_links_delete_and_audit_immutability_rejected_by_triggers() -> None:
    bootstrap, isolated = _open_db()
    primary_exc: BaseException | None = None
    try:
        now = datetime.now(UTC)
        g2_id = uuid.uuid4()
        att_id = uuid.uuid4()
        ik, tk = generate_opaque_object_keys(att_id)

        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, :trk, :cid, 'Fault second grievance', 'Second grievance isolating cross-links.', "
                    "'en', 'C001', 'D001', 'Hadgaon', 'SUBMITTED', 'HIGH', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                ),
                {
                    "gid": g2_id,
                    "trk": f"NYAY-2026-FI63{uuid.uuid4().hex[:8].upper()}",
                    "cid": CI_CITIZEN_ID,
                    "due": now + timedelta(days=5),
                    "sub": now,
                },
            )

        # Cross-grievance assignment link rejected
        wrong_asgn = uuid.uuid4()
        with isolated.engine.connect() as conn:
            asgn_id = conn.execute(
                text("SELECT id FROM app.grievance_assignments WHERE grievance_id = :gid LIMIT 1"),
                {"gid": CI_WORKFLOW_GRIEVANCE_ID},
            ).scalar_one()
        with pytest.raises(Exception):
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.grievance_attachments ("
                        "id, grievance_id, uploaded_by, evidence_type, assignment_id, storage_bucket, storage_object_key, "
                        "thumbnail_object_key, source_mime_type, source_size_bytes, source_sha256, "
                        "mime_type, file_size_bytes, thumbnail_size_bytes, width, height, thumbnail_width, thumbnail_height, "
                        "content_sha256, thumbnail_sha256, upload_status, request_fingerprint, pending_expires_at, created_at, updated_at"
                        ") VALUES ("
                        ":aid, :gid, :uid, 'OFFICER_RESOLUTION', :asgn, 'grievance-evidence', :ik, :tk, "
                        "'image/jpeg', 100, :h1, 'image/webp', 80, 40, 100, 100, 50, 50, :h2, :h3, "
                        "'PENDING', :fp, :exp, :sub, :sub)"
                    ),
                    {
                        "aid": wrong_asgn,
                        "gid": g2_id,
                        "uid": CI_CITIZEN_ID,
                        "asgn": asgn_id,
                        "ik": ik,
                        "tk": tk,
                        "h1": "a" * 64,
                        "h2": "b" * 64,
                        "h3": "c" * 64,
                        "fp": "d" * 64,
                        "exp": now + timedelta(minutes=30),
                        "sub": now,
                    },
                )

        # Valid insert + verify physical DELETE & audit UPDATE/DELETE blocked
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievance_attachments ("
                    "id, grievance_id, uploaded_by, evidence_type, storage_bucket, storage_object_key, "
                    "thumbnail_object_key, source_mime_type, source_size_bytes, source_sha256, "
                    "mime_type, file_size_bytes, thumbnail_size_bytes, width, height, thumbnail_width, thumbnail_height, "
                    "content_sha256, thumbnail_sha256, upload_status, request_fingerprint, "
                    "storage_object_written, thumbnail_object_written, pending_expires_at, finalized_at, created_at, updated_at"
                    ") VALUES ("
                    ":aid, :gid, :uid, 'CITIZEN_INITIAL', 'grievance-evidence', :ik, :tk, "
                    "'image/jpeg', 100, :h1, 'image/webp', 80, 40, 100, 100, 50, 50, :h2, :h3, "
                    "'LINKED', :fp, true, true, :exp, :sub, :sub, :sub)"
                ),
                {
                    "aid": att_id,
                    "gid": g2_id,
                    "uid": CI_CITIZEN_ID,
                    "ik": ik,
                    "tk": tk,
                    "h1": "e" * 64,
                    "h2": "f" * 64,
                    "h3": "1" * 64,
                    "fp": "2" * 64,
                    "exp": now + timedelta(minutes=30),
                    "sub": now,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO app.grievance_attachment_audit ("
                    "attachment_id, grievance_id, event_type, actor_user_id, actor_role, detail_code, occurred_at"
                    ") VALUES (:aid, :gid, 'EVIDENCE_LINKED', :uid, 'CITIZEN', 'SEED', :sub)"
                ),
                {"aid": att_id, "gid": g2_id, "uid": CI_CITIZEN_ID, "sub": now},
            )

        with pytest.raises(Exception):
            with isolated.engine.begin() as conn:
                conn.execute(text("DELETE FROM app.grievance_attachments WHERE id = :aid"), {"aid": att_id})
        with pytest.raises(Exception):
            with isolated.engine.begin() as conn:
                conn.execute(text("UPDATE app.grievance_attachment_audit SET detail_code = 'MUTATED' WHERE attachment_id = :aid"), {"aid": att_id})
        with pytest.raises(Exception):
            with isolated.engine.begin() as conn:
                conn.execute(text("DELETE FROM app.grievance_attachment_audit WHERE attachment_id = :aid"), {"aid": att_id})
        with pytest.raises(Exception):
            with isolated.engine.begin() as conn:
                conn.execute(text("UPDATE app.grievance_attachments SET content_sha256 = :bad WHERE id = :aid"), {"bad": "9" * 64, "aid": att_id})
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            cleanup_isolated_grievance_database(bootstrap, isolated)
        except BaseException:
            if primary_exc is None:
                raise
        finally:
            bootstrap.engine.dispose()
