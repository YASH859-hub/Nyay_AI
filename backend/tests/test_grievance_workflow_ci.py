from __future__ import annotations

from pathlib import Path

from scripts.ci.verify_phase_5b_postgres import (
    compare_workflow_ci_fingerprints,
    validate_ci_environment,
)


def test_phase_5b_ci_workflow_yaml_and_fail_closed_guards(monkeypatch):
    wf_path = Path(".github/workflows/phase-5b-postgres.yml")
    assert wf_path.exists()
    raw = wf_path.read_text(encoding="utf-8")

    assert "pull_request_target" not in raw
    assert "contents: read" in raw
    assert "continue-on-error" not in raw
    assert "pgvector/pgvector:pg17" in raw
    assert "Apply Migration 007 twice and verify shared table preservation" in raw
    assert "Run Phase 5B PostgreSQL integration tests" in raw
    assert "Run Phase 5B database fault-injection tests" in raw
    assert "Run Phase 5B verifier fault-injection tests" in raw
    assert "Run Phase 5B Docker verifier twice" in raw
    assert "Validate pytest JUnit XML test accounting" in raw
    assert "Verify BASELINE B preservation and clean post-test state" in raw

    # Disposability guard rejects Supabase or missing TEST_DISPOSABLE_MUTATION
    monkeypatch.delenv("TEST_DISPOSABLE_MUTATION", raising=False)
    try:
        validate_ci_environment(stage="pre-marker")
    except RuntimeError:
        pass
    else:
        raise AssertionError("Expected RuntimeError when TEST_DISPOSABLE_MUTATION is missing")

    # Preservation comparison flags diffs
    base = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_assignments": 1},
        "digests": {"grievance_assignments": "abc"},
        "phase5a_posture": "p5a",
        "phase5b_posture": "p5b",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    curr = {
        "database": "nyay_grievance_test",
        "counts": {"grievance_assignments": 2},
        "digests": {"grievance_assignments": "def"},
        "phase5a_posture": "p5a",
        "phase5b_posture": "p5b",
        "synthetic_roles": [],
        "unexpected_child_dbs": [],
        "idle_in_transaction_count": 0,
    }
    diffs = compare_workflow_ci_fingerprints(base, curr, scope="full")
    assert any("grievance_assignments" in d for d in diffs)
