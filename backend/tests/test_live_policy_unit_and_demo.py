"""Offline unit, demonstration (Section K), ZIP security, and API RBAC tests for Extension 01."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import io
from pathlib import Path
from uuid import uuid4
import zipfile

from fastapi.testclient import TestClient
import pytest

from backend.app.api.auth_dependencies import get_current_user
from backend.app.main import app
from backend.app.policies.live import (
    DynamicFieldDefinition,
    DynamicFieldType,
    EvidenceMode,
    FieldValidationCode,
)
from backend.app.policies.live.loader import (
    MAX_ZIP_COMPRESSED_BYTES,
    load_policy_snapshot_from_csv_texts,
    load_policy_snapshot_from_zip,
    load_v1_baseline_snapshot,
)
from backend.app.policies.live.resolver import (
    ASIA_KOLKATA,
    compute_effective_due_date,
    resolve_effective_policy,
)
from backend.app.policies.live.validator import validate_dynamic_answers
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.grievance_policy import compute_request_fingerprint
from scripts.verify_live_policy import _make_synthetic_zip, _synthetic_v2_v4_csvs


def _snapshot(ver: str):
    packs = _synthetic_v2_v4_csvs()
    res = load_policy_snapshot_from_zip(_make_synthetic_zip(ver, packs[ver]), requested_version=ver)
    assert res.valid and res.snapshot is not None
    return res.snapshot


def test_demo_01_and_02_c001_nanded_and_hadgaon_across_v1_to_v4():
    v1 = load_v1_baseline_snapshot()
    v2, v3, v4 = _snapshot("V2"), _snapshot("V3"), _snapshot("V4")
    demo_date = date(2026, 12, 29)
    submitted_dt = datetime(2026, 12, 29, 0, 0, tzinfo=ASIA_KOLKATA).astimezone(UTC)

    # Demo 1: C001 Nanded
    e1 = resolve_effective_policy(v1, category_id="C001", taluka_name="Nanded", submitted_at=submitted_dt)
    assert (e1.effective_department_id, e1.effective_sla_days, compute_effective_due_date(demo_date, e1.effective_sla_days)) == ("D001", 5, date(2027, 1, 3))

    e2 = resolve_effective_policy(v2, category_id="C001", taluka_name="Nanded", submitted_at=submitted_dt)
    assert (e2.effective_department_id, e2.effective_sla_days, compute_effective_due_date(demo_date, e2.effective_sla_days)) == ("D021", 4, date(2027, 1, 2))
    assert e2.missing_fields == ("landmark",)
    assert e2.evidence_mode is EvidenceMode.ORIGINAL
    assert e2.escalation_hours_str == "24|12"

    e3 = resolve_effective_policy(v3, category_id="C001", taluka_name="Nanded", submitted_at=submitted_dt)
    assert (e3.effective_department_id, e3.effective_sla_days, compute_effective_due_date(demo_date, e3.effective_sla_days)) == ("D021", 2, date(2026, 12, 31))
    assert e3.missing_fields == ("landmark", "access_blocked")
    assert e3.evidence_mode is EvidenceMode.BEFORE_AFTER
    assert e3.escalation_hours_str == "24|12"

    e4 = resolve_effective_policy(v4, category_id="C001", taluka_name="Nanded", submitted_at=submitted_dt)
    assert (e4.effective_department_id, e4.effective_sla_days, compute_effective_due_date(demo_date, e4.effective_sla_days)) == ("D021", 3, date(2027, 1, 1))
    assert e4.missing_fields == ("landmark", "access_blocked", "days_seen")
    assert e4.evidence_mode is EvidenceMode.BEFORE_AFTER
    assert e4.escalation_hours_str == "12|6"

    # Demo 2: C001 Hadgaon
    h2 = resolve_effective_policy(v2, category_id="C001", taluka_name="Hadgaon", submitted_at=submitted_dt)
    assert h2.effective_department_id == "D001"
    assert h2.effective_sla_days == 3
    assert h2.local_rule_applied is True
    assert h2.human_review_required is True
    assert h2.effective_assignee == "Public Works Department - Duty Officer (Demo)"

    h3 = resolve_effective_policy(v3, category_id="C001", taluka_name="Hadgaon", submitted_at=submitted_dt)
    assert (h3.effective_department_id, h3.effective_sla_days, h3.human_review_required) == ("D021", 2, False)

    h4 = resolve_effective_policy(v4, category_id="C001", taluka_name="Hadgaon", submitted_at=submitted_dt)
    assert (h4.effective_department_id, h4.effective_sla_days, h4.human_review_required) == ("D021", 3, False)


def test_demo_03_and_04_protected_c017_and_c028_nanded_v2_local_review():
    v2, v4 = _snapshot("V2"), _snapshot("V4")
    c017 = resolve_effective_policy(v4, category_id="C017", taluka_name="Nanded")
    assert c017.identity_protected is True
    assert c017.human_review_required is True
    assert c017.auto_resolution_eligible is False

    c028_v2 = resolve_effective_policy(v2, category_id="C028", taluka_name="Nanded")
    assert c028_v2.local_rule_applied is True
    assert c028_v2.human_review_required is True
    assert c028_v2.auto_resolution_eligible is False


def test_demo_07_and_08_v4_revalidation_and_overdue_original_age_preserved():
    v2, v4 = _snapshot("V2"), _snapshot("V4")
    old_sub = datetime(2026, 12, 20, 0, 0, tzinfo=ASIA_KOLKATA).astimezone(UTC)

    r2 = resolve_effective_policy(v2, category_id="C028", taluka_name="Nanded", submitted_at=old_sub, answers={"affected_sites": 150})
    assert r2.requires_follow_up is False
    assert r2.invalid_fields == ()

    # Under V4 affected_sites narrows to 1..100 -> 150 becomes invalid; original_submitted_at preserved!
    r4 = resolve_effective_policy(v4, category_id="C028", taluka_name="Nanded", submitted_at=old_sub, answers={"affected_sites": 150})
    assert r4.requires_follow_up is True
    assert r4.invalid_fields[0].field_id == "affected_sites"
    assert r4.invalid_fields[0].code is FieldValidationCode.INTEGER_OUT_OF_RANGE
    assert r4.original_submitted_at == old_sub
    assert r4.effective_deadline == old_sub + timedelta(days=3)


def test_dynamic_answer_validation_edge_cases():
    fields = (
        DynamicFieldDefinition(field_id="landmark", prompt="Landmark", type=DynamicFieldType.TEXT),
        DynamicFieldDefinition(field_id="affected_sites", prompt="Sites", type=DynamicFieldType.INTEGER, minimum=1, maximum=100),
        DynamicFieldDefinition(field_id="recurring", prompt="Recurring", type=DynamicFieldType.BOOLEAN),
        DynamicFieldDefinition(field_id="impact", prompt="Impact", type=DynamicFieldType.ENUM, options=("single", "street")),
    )
    # Valid including boolean False (never treated as missing!)
    ok = validate_dynamic_answers(
        fields,
        {"landmark": "  Bus Stand  ", "affected_sites": 10, "recurring": False, "impact": "single"},
    )
    assert ok.valid is True
    assert ok.normalized_answers == {
        "landmark": "Bus Stand",
        "affected_sites": 10,
        "recurring": False,
        "impact": "single",
    }

    # Reject string numbers, floats, Python bool as integer, blank text, unknown enum
    bad = validate_dynamic_answers(
        fields,
        {"landmark": "   ", "affected_sites": True, "recurring": "false", "impact": "district"},
    )
    assert bad.valid is False
    codes = {i.field_id: i.code for i in bad.invalid_fields}
    assert codes == {
        "landmark": FieldValidationCode.INVALID_TEXT,
        "affected_sites": FieldValidationCode.INVALID_INTEGER,
        "recurring": FieldValidationCode.INVALID_BOOLEAN,
        "impact": FieldValidationCode.INVALID_ENUM,
    }

    bad_float = validate_dynamic_answers(fields[1:2], {"affected_sites": 2.5})
    assert bad_float.invalid_fields[0].code is FieldValidationCode.INVALID_INTEGER

    bad_str_int = validate_dynamic_answers(fields[1:2], {"affected_sites": "25"})
    assert bad_str_int.invalid_fields[0].code is FieldValidationCode.INVALID_INTEGER

    bad_json = validate_dynamic_answers(fields, "[1,2,3]")
    assert bad_json.invalid_fields[0].code is FieldValidationCode.INVALID_ANSWER_OBJECT


def test_loader_rejects_real_contacts_bad_zip_paths_symlinks_and_oversized_archives():
    packs = _synthetic_v2_v4_csvs()
    bad_depts = packs["V2"]["department_directory.csv"].replace("False,Synthetic", "True,Synthetic", 1)
    res_real = load_policy_snapshot_from_csv_texts(
        policy_version="V2",
        csv_texts={**packs["V2"], "department_directory.csv": bad_depts},
    )
    assert not res_real.valid
    assert any(e.code == "REAL_CONTACT_FORBIDDEN" for e in res_real.errors)

    # Path traversal
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("V2/../../etc/passwd", "root")
    res_trav = load_policy_snapshot_from_zip(buf.getvalue(), requested_version="V2")
    assert not res_trav.valid and res_trav.errors[0].code == "UNSAFE_ARCHIVE_PATH"

    # Symlink entry
    buf_sym = io.BytesIO()
    with zipfile.ZipFile(buf_sym, "w") as zf:
        zi = zipfile.ZipInfo("V2/fields.csv")
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "target")
    res_sym = load_policy_snapshot_from_zip(buf_sym.getvalue(), requested_version="V2")
    assert not res_sym.valid and res_sym.errors[0].code == "UNSAFE_ARCHIVE_SYMLINK"

    # Oversized archive
    res_big = load_policy_snapshot_from_zip(b"0" * (MAX_ZIP_COMPRESSED_BYTES + 1), requested_version="V2")
    assert not res_big.valid and res_big.errors[0].code == "ARCHIVE_TOO_LARGE"


def test_grievance_fingerprint_preserves_v1_and_incorporates_dynamic_answers():
    base_req = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Large pothole causing accidents near main road.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
    )
    fp_v1 = compute_request_fingerprint(base_req)
    assert len(fp_v1) == 64

    with_ans_1 = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Large pothole causing accidents near main road.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        answers={"landmark": "Bus stand", "access_blocked": False},
    )
    with_ans_2 = GrievanceCreateRequest(
        title="Pothole near bus stand",
        description="Large pothole causing accidents near main road.",
        category_id="C001",
        taluka_name="Nanded",
        original_language=PreferredLanguage.ENGLISH,
        answers={"access_blocked": False, "landmark": "Bus stand"},
    )
    assert compute_request_fingerprint(with_ans_1) == compute_request_fingerprint(with_ans_2)
    assert compute_request_fingerprint(with_ans_1) != fp_v1


def test_admin_policy_endpoints_reject_unauthenticated_and_non_admin_callers():
    client = TestClient(app)

    # Unauthenticated -> 401
    assert client.get("/api/v1/policies/active").status_code == 401
    assert client.get("/api/v1/admin/policies/history").status_code == 401

    # Citizen calling admin endpoint -> 403
    citizen = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    staff = AuthenticatedUserContext(
        user_id=uuid4(),
        platform_role=PlatformRole.STAFF,
        is_active=True,
        taluka_name="Nanded",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.SUPERVISOR,
            ),
        ),
    )

    try:
        app.dependency_overrides[get_current_user] = lambda: citizen
        assert client.get("/api/v1/admin/policies/history").status_code == 403

        app.dependency_overrides[get_current_user] = lambda: staff
        assert client.get("/api/v1/admin/policies/history").status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_portable_invalid_v3_snapshots_rejected_and_v2_preserved(tmp_path: Path):
    """Portable offline regression covering all 4 invalid V3 failure classes without external paths."""
    from backend.app.policies.live.loader import load_policy_snapshot_from_dir

    packs = _synthetic_v2_v4_csvs()

    # Build portable synthetic V2 and V3 directories inside tmp_path
    v2_dir = tmp_path / "V2"
    v3_dir = tmp_path / "V3"
    v2_dir.mkdir(parents=True, exist_ok=True)
    v3_dir.mkdir(parents=True, exist_ok=True)

    for fname, content in packs["V2"].items():
        (v2_dir / fname).write_text(content, encoding="utf-8")
    for fname, content in packs["V3"].items():
        (v3_dir / fname).write_text(content, encoding="utf-8")

    # 1. Duplicate category ID (appended at line 5)
    dup_csv = (
        packs["V3"]["grievance_category_master.csv"]
        + "C001,Roads and Infrastructure,Duplicate row,D021,Road Inspection Cell,Officer,2,False,False,HIGH,True,Dup,landmark,before_after\n"
    )
    # 2. Unknown department reference (line 2, C001 -> D999)
    unk_dept_csv = packs["V3"]["grievance_category_master.csv"].replace("D021", "D999", 1)
    # 3. Unknown required field reference (line 2, C001 -> floor_number)
    unk_field_csv = packs["V3"]["grievance_category_master.csv"].replace(
        "landmark|access_blocked", "landmark|floor_number", 1
    )
    # 4. Unsafe automatic closure on protected category C017 (line 3)
    unsafe_csv = packs["V3"]["grievance_category_master.csv"].replace(
        "True,True,CRITICAL,False", "True,True,CRITICAL,True", 1
    )

    # Start with active V2 snapshot
    v2_load = load_policy_snapshot_from_dir(v2_dir, policy_version="V2")
    assert v2_load.valid and v2_load.snapshot is not None
    active_snapshot = v2_load.snapshot

    invalid_cases = (
        ("duplicate_id.csv", dup_csv, "DUPLICATE_CATEGORY_ID", "C001"),
        ("unknown_department.csv", unk_dept_csv, "UNKNOWN_DEPARTMENT", "C001"),
        ("unknown_field.csv", unk_field_csv, "UNKNOWN_FIELD", "C001"),
        ("unsafe_closure.csv", unsafe_csv, "UNSAFE_AUTO_RESOLUTION", "C017"),
    )
    for label, bad_csv, expected_code, expected_id in invalid_cases:
        # Exercise directory loader AND ZIP archive loader on each invalid V3 snapshot
        case_dir = tmp_path / label.replace(".csv", "")
        case_dir.mkdir(parents=True, exist_ok=True)
        bad_pack = {**packs["V3"], "grievance_category_master.csv": bad_csv}
        for fname, content in bad_pack.items():
            (case_dir / fname).write_text(content, encoding="utf-8")

        dir_load = load_policy_snapshot_from_dir(case_dir, policy_version="V3")
        zip_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V3", bad_pack), requested_version="V3"
        )
        for res in (dir_load, zip_load):
            assert res.valid is False, f"{label} should have been rejected"
            assert res.snapshot is None
            assert any(
                err.code == expected_code
                and err.file == "grievance_category_master.csv"
                and err.identifier == expected_id
                and isinstance(err.line, int)
                and err.line >= 2
                for err in res.errors
            ), f"{label}: expected {expected_code}/{expected_id}, got {res.errors}"
        # V2 remains active after every rejected V3 snapshot
        assert active_snapshot.policy_version == "V2"

    # Valid V3 subsequently loads and activates cleanly
    v3_load = load_policy_snapshot_from_dir(v3_dir, policy_version="V3")
    assert v3_load.valid and v3_load.snapshot is not None
    active_snapshot = v3_load.snapshot
    assert active_snapshot.policy_version == "V3"
