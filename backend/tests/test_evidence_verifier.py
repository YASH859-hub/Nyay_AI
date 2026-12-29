"""Offline tests for Phase 6.3 verifier, cleanup dry-run safety, OpenAPI & migration contracts."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.tests.test_evidence_service_and_api import _build_sqlite_env
from scripts.cleanup_grievance_evidence import main as cleanup_main
from scripts.verify_evidence import main as verify_evidence_main


def test_verify_evidence_offline_passes_all_mandatory_checks() -> None:
    rc = verify_evidence_main(["--offline"])
    assert rc == 0


def test_openapi_artifact_matches_runtime_and_evidence_routes() -> None:
    runtime_spec = app.openapi()
    artifact_path = Path(__file__).resolve().parents[2] / "artifacts" / "openapi.json"
    artifact_spec = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert sorted(runtime_spec["paths"].keys()) == sorted(artifact_spec["paths"].keys())
    for expected in (
        "/api/v1/grievances/{grievance_id}/attachments",
        "/api/v1/grievances/{grievance_id}/evidence-comparison",
        "/api/v1/attachments/{attachment_id}/access",
        "/api/v1/attachments/{attachment_id}",
        "/api/v1/staff/grievances/{grievance_id}/resolution-evidence",
    ):
        assert expected in runtime_spec["paths"]


def test_cleanup_worker_defaults_to_dry_run_and_never_touches_active_rows(monkeypatch, capsys) -> None:
    engine, SessionLocal, opener_factory, ids = _build_sqlite_env()
    try:
        from backend.app.core.config import Settings

        monkeypatch.setattr("scripts.cleanup_grievance_evidence._open_session", opener_factory)
        monkeypatch.setattr(
            "scripts.cleanup_grievance_evidence.get_settings",
            lambda: Settings(_env_file=None, evidence_enabled=True),
        )
        rc = cleanup_main([])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "dry-run"
        assert payload["deleted_count"] == 0
    finally:
        engine.dispose()


def test_anonymous_evidence_endpoints_require_authentication_401() -> None:
    gid = uuid4()
    aid = uuid4()
    with TestClient(app) as client:
        for method, path in (
            ("GET", f"/api/v1/grievances/{gid}/attachments"),
            ("GET", f"/api/v1/grievances/{gid}/evidence-comparison"),
            ("GET", f"/api/v1/attachments/{aid}/access"),
            ("DELETE", f"/api/v1/attachments/{aid}"),
            ("GET", f"/api/v1/staff/grievances/{gid}/evidence-assessment"),
        ):
            r = client.request(method, path)
            assert r.status_code == 401


def test_verify_hosted_storage_contract_distinguishes_private_policy_and_failures() -> None:
    import httpx
    import pytest
    from backend.app.storage.base import BucketInfo
    from backend.app.storage.exceptions import StorageUnavailableError
    from backend.app.storage.supabase_storage import SupabaseStorageAdapter
    from scripts.verify_evidence import (
        EXPECTED_EVIDENCE_CHECK_CONSTRAINTS,
        parse_pg_bool_ast,
        verify_hosted_storage_contract,
    )

    class _FakeAdapter:
        def __init__(self, info=None, exc=None):
            self._info = info
            self._exc = exc

        def inspect_bucket(self, *, bucket: str):
            if self._exc is not None:
                raise self._exc
            return self._info

    # 1. Exact valid bucket configuration passes all 3 checks
    ok_res = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp"))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert ok_res == {
        "hosted_storage_bucket_identity": "PASS",
        "hosted_storage_bucket_private": "PASS",
        "hosted_storage_bucket_policy": "PASS",
    }

    # 2. Wrong bucket identity fails
    wrong_id = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="other-bucket", public=False, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp"))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert wrong_id["hosted_storage_bucket_identity"] == "FAIL"

    # 3. Public bucket fails
    pub_res = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="grievance-evidence", public=True, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp"))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert pub_res["hosted_storage_bucket_private"] == "FAIL"

    # 4. Missing file_size_limit, wrong file_size_limit, unrestricted MIMEs, subset MIMEs, or extra unapproved MIMEs ALL fail
    for bad_info in (
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=None, allowed_mime_types=("image/jpeg", "image/png", "image/webp")),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=10485760, allowed_mime_types=("image/jpeg", "image/png", "image/webp")),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=1024, allowed_mime_types=("image/jpeg", "image/png", "image/webp")),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=None),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=()),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png")),
        BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp", "image/svg+xml")),
    ):
        res = verify_hosted_storage_contract(_FakeAdapter(info=bad_info), bucket="grievance-evidence", max_file_bytes=5242880)
        assert res["hosted_storage_bucket_policy"] == "FAIL"

    # 5. Adapter error fails closed on all 3 keys
    err_res = verify_hosted_storage_contract(
        _FakeAdapter(exc=RuntimeError("bucket unavailable")),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert err_res == {
        "hosted_storage_bucket_identity": "FAIL",
        "hosted_storage_bucket_private": "FAIL",
        "hosted_storage_bucket_policy": "FAIL",
    }

    # 6. SupabaseStorageAdapter.inspect_bucket rejects missing/malformed security metadata without coercion
    for bad_json in (
        {"name": "grievance-evidence"},  # missing public
        {"name": "grievance-evidence", "public": "false"},  # non-bool public
        {"public": False},  # missing name/id
        {"name": "grievance-evidence", "public": False, "file_size_limit": "5242880"},  # non-int limit
        {"name": "grievance-evidence", "public": False, "file_size_limit": True},  # bool limit
        {"name": "grievance-evidence", "public": False, "allowed_mime_types": "image/jpeg"},  # non-list mimes
    ):
        client = httpx.Client(transport=httpx.MockTransport(lambda _r, j=bad_json: httpx.Response(200, json=j)))
        adapter = SupabaseStorageAdapter(supabase_url="https://demo.supabase.co", secret_key="sb_secret_test", client=client)
        with pytest.raises(StorageUnavailableError):
            adapter.inspect_bucket(bucket="grievance-evidence")

    # 7. AST parser validates all 26 CHECK constraints and catches weakened token-preserving mutations
    for expr in EXPECTED_EVIDENCE_CHECK_CONSTRAINTS.values():
        assert parse_pg_bool_ast(expr) is not None

    assert parse_pg_bool_ast("CHECK (((file_size_bytes > 0) AND (file_size_bytes <= 5242880)))") == parse_pg_bool_ast(
        EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_file_size_check")]
    )
    assert parse_pg_bool_ast("CHECK (((file_size_bytes > 0) OR (file_size_bytes <= 5242880)))") != parse_pg_bool_ast(
        EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_file_size_check")]
    )
    assert parse_pg_bool_ast("CHECK (((a = 1 OR b = 2) AND c = 3))") != parse_pg_bool_ast("CHECK ((a = 1 OR (b = 2 AND c = 3)))")


def test_fix05_ast_and_sql_verifiers_preserve_case_boolean_grouping_regex_and_bounds() -> None:
    """FIX-05: Verifier AST, normalizer, and SQL audits preserve case-sensitive literals and boolean grouping."""
    from scripts.verify_evidence import (
        EXPECTED_EVIDENCE_CHECK_CONSTRAINTS,
        _normalize_pg_expr,
        parse_pg_bool_ast,
    )

    # 1. Weaker boolean grouping: (A OR B) AND C != A OR (B AND C)
    ts_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_timestamps_check")]
    ts_weakened = (
        "CHECK (((updated_at >= created_at) AND (pending_expires_at >= created_at) "
        "AND (processing_lease_expires_at IS NULL) OR (processing_lease_expires_at >= created_at)))"
    )
    assert parse_pg_bool_ast(ts_weakened) != parse_pg_bool_ast(ts_expected)

    wf_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_workflow_scope_check")]
    wf_weakened = (
        "CHECK ((evidence_type <> 'OFFICER_RESOLUTION' OR assignment_id IS NOT NULL) "
        "OR (evidence_type = 'OFFICER_RESOLUTION' AND assignment_id IS NULL))"
    )
    assert parse_pg_bool_ast(wf_weakened) != parse_pg_bool_ast(wf_expected)

    # 2. Altered literal case inside quoted strings MUST be rejected
    st_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_status_check")]
    st_lower = st_expected.replace("'LINKED'", "'linked'")
    assert parse_pg_bool_ast(st_lower) != parse_pg_bool_ast(st_expected)
    assert "'LINKED'" in _normalize_pg_expr(st_expected)
    assert "'linked'" in _normalize_pg_expr(st_lower)

    # 3. Modified regex pattern (case class or length) MUST be rejected
    sha_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_content_sha256_check")]
    assert parse_pg_bool_ast("CHECK ((content_sha256 ~ '^[0-9A-F]{64}$'::text))") != parse_pg_bool_ast(sha_expected)
    assert parse_pg_bool_ast("CHECK ((content_sha256 ~ '^[0-9a-f]{32}$'::text))") != parse_pg_bool_ast(sha_expected)

    # 4. Additional permissive OR clause MUST be rejected
    fs_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_file_size_check")]
    assert parse_pg_bool_ast("CHECK (((file_size_bytes > 0) AND (file_size_bytes <= 5242880)) OR (file_size_bytes = 99999999))") != parse_pg_bool_ast(fs_expected)

    # 5. Weakened index predicate grouping and altered literal case MUST be rejected
    ready_pred = "upload_status = 'READY'"
    assert parse_pg_bool_ast("upload_status = 'ready'") != parse_pg_bool_ast(ready_pred)
    assert parse_pg_bool_ast("upload_status = 'READY' OR upload_status = 'PENDING'") != parse_pg_bool_ast(ready_pred)
    assert parse_pg_bool_ast("(upload_status = 'READY'::text)") == parse_pg_bool_ast(ready_pred)

    # 6. Incorrect inclusive vs exclusive numeric boundaries MUST be rejected
    assert parse_pg_bool_ast("CHECK (((file_size_bytes >= 0) AND (file_size_bytes <= 5242880)))") != parse_pg_bool_ast(fs_expected)
    assert parse_pg_bool_ast("CHECK (((file_size_bytes > 0) AND (file_size_bytes < 5242880)))") != parse_pg_bool_ast(fs_expected)

    # 7. Valid equivalent PostgreSQL formatting (casts, pg_catalog., whitespace, keyword case) MUST pass
    cap_expected = EXPECTED_EVIDENCE_CHECK_CONSTRAINTS[("grievance_attachments", "grievance_attachments_caption_check")]
    assert parse_pg_bool_ast(
        "CHECK ((caption is null) or ((pg_catalog.length(pg_catalog.btrim(caption)) >= 1) "
        "and (pg_catalog.length(pg_catalog.btrim(caption)) <= 300) "
        "and (caption = pg_catalog.btrim(caption)) "
        "and (pg_catalog.strpos(caption, '<'::text) = 0) and (pg_catalog.strpos(caption, '>'::text) = 0)))"
    ) == parse_pg_bool_ast(cap_expected)
    assert parse_pg_bool_ast(
        "CHECK ((upload_status = ANY (ARRAY['PENDING'::text, 'READY'::text, 'LINKED'::text, 'FAILED'::text, 'DELETE_PENDING'::text, 'DELETED'::text, 'EXPIRED'::text]::text[])))"
    ) == parse_pg_bool_ast(st_expected)

    # 8. Valid redundant parentheses MUST pass
    assert parse_pg_bool_ast("CHECK (((((file_size_bytes > 0) AND (file_size_bytes <= 5242880)))))") == parse_pg_bool_ast(fs_expected)
    assert parse_pg_bool_ast(
        "CHECK (((((updated_at >= created_at) AND (pending_expires_at >= created_at)) "
        "AND ((processing_lease_expires_at IS NULL) OR (processing_lease_expires_at >= created_at)) "
        "AND ((finalized_at IS NULL) OR (finalized_at >= created_at)) "
        "AND ((deleted_at IS NULL) OR (deleted_at >= created_at)))))"
    ) == parse_pg_bool_ast(ts_expected)

    # 9. Unary NOT grouping is preserved
    assert parse_pg_bool_ast("CHECK ((NOT (a = 1 OR b = 2)))") != parse_pg_bool_ast("CHECK (((NOT (a = 1)) OR (b = 2)))")
    assert parse_pg_bool_ast("CHECK ((NOT (a = 'Foo')))") != parse_pg_bool_ast("CHECK ((NOT (a = 'foo')))")
    assert parse_pg_bool_ast("CHECK ((not ((a = 'Foo'::text))))") == parse_pg_bool_ast("CHECK ((NOT (a = 'Foo')))")

    # 10. SQL verification scripts no longer lowercase or strip parentheses from CHECK/index expressions
    repo_root = Path(__file__).resolve().parents[2]
    for rel in (
        "scripts/sql/migrations/011_grievance_evidence.sql",
        "scripts/sql/verification/phase_6_3_evidence.sql",
    ):
        sql_text = (repo_root / rel).read_text(encoding="utf-8")
        assert "lower(pg_catalog.pg_get_constraintdef" not in sql_text
        assert "lower(pg_catalog.pg_get_expr" not in sql_text
        assert "[()]" not in sql_text
