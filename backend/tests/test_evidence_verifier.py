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
        ):
            r = client.request(method, path)
            assert r.status_code == 401


def test_verify_hosted_storage_contract_distinguishes_private_policy_and_failures() -> None:
    from backend.app.storage.base import BucketInfo
    from scripts.verify_evidence import verify_hosted_storage_contract

    class _FakeAdapter:
        def __init__(self, info=None, exc=None):
            self._info = info
            self._exc = exc

        def inspect_bucket(self, *, bucket: str):
            if self._exc is not None:
                raise self._exc
            return self._info

    ok_res = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp"))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert ok_res == {"hosted_storage_bucket_private": "PASS", "hosted_storage_bucket_policy": "PASS"}

    pub_res = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="grievance-evidence", public=True, file_size_limit=5242880, allowed_mime_types=("image/jpeg", "image/png", "image/webp"))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert pub_res["hosted_storage_bucket_private"] == "FAIL"

    bad_policy = verify_hosted_storage_contract(
        _FakeAdapter(info=BucketInfo(bucket="grievance-evidence", public=False, file_size_limit=1024, allowed_mime_types=("image/jpeg",))),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert bad_policy["hosted_storage_bucket_private"] == "PASS"
    assert bad_policy["hosted_storage_bucket_policy"] == "FAIL"

    err_res = verify_hosted_storage_contract(
        _FakeAdapter(exc=RuntimeError("bucket unavailable")),
        bucket="grievance-evidence",
        max_file_bytes=5242880,
    )
    assert err_res == {"hosted_storage_bucket_private": "FAIL", "hosted_storage_bucket_policy": "FAIL"}
