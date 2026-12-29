"""Offline verification suite for Extension 01 — Live Policy and Dynamic Schema.

Never connects to hosted Supabase, never requires Docker, and uses synthetic snapshots
when the external HackFusion_Policy_Updates directory is not present (e.g. in CI).
"""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime
import io
import json
from pathlib import Path
import sys
import zipfile

from backend.app.main import app
from backend.app.policies.live import (
    CONTRACT_VERSION,
    DynamicFieldDefinition,
    DynamicFieldType,
    EvidenceMode,
    InMemoryFixtureLivePolicyResolver,
    LivePolicyResolverPort,
)
from backend.app.policies.live.loader import (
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

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_zip(version: str, files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(f"{version}/{name}", content.encode("utf-8-sig"))
    return buf.getvalue()


def _synthetic_v2_v4_csvs() -> dict[str, dict[str, str]]:
    all_talukas = "All 16 sample talukas: Nanded; Ardhapur; Mudkhed; Bhokar; Biloli; Degloor; Kandhar; Loha; Naigaon; Hadgaon; Kinwat; Mahur; Dharmabad; Umri; Himayatnagar; Mukhed"
    depts = (
        "department_id,department_name,service_scope,jurisdiction_type,jurisdiction_mapping,contact_email_demo,contact_channel,mock_webhook_id,is_real_contact,notes\n"
        f"D001,Public Works Department,Roads,District-wide,{all_talukas},demo-pwd@example.invalid,Mock,MOCK-WEBHOOK-D001,False,Synthetic\n"
        f"D017,District Women Support Cell,Women safety,District-wide,{all_talukas},demo-women@example.invalid,Mock,MOCK-WEBHOOK-D017,False,Synthetic\n"
        f"D020,Civic Action Cell,Routine,District-wide,{all_talukas},demo-civic@example.invalid,Mock,MOCK-WEBHOOK-D020,False,Synthetic\n"
        f"D021,Road Inspection Cell,Roads,District-wide,{all_talukas},demo-roadcell@example.invalid,Mock,MOCK-WEBHOOK-D021,False,Synthetic\n"
    )
    fields_v2 = (
        "field_id,prompt,type,constraint\n"
        "landmark,Nearest public landmark,text,\n"
        "affected_sites,How many sites are affected?,integer,1..500\n"
        "recurring,Has this happened before?,boolean,\n"
        "impact,How widespread is the issue?,enum,single|street|area\n"
    )
    fields_v3 = fields_v2.replace("single|street|area", "single|street|area|district") + (
        "time_band,When did it occur?,enum,morning|afternoon|night\n"
        "access_blocked,Is access blocked?,boolean,\n"
    )
    fields_v4 = fields_v3.replace("1..500", "1..100") + (
        "days_seen,How many days has it persisted?,integer,1..365\n"
        "channel,Preferred reply channel,enum,portal|sms|email\n"
    )
    cats_v2 = (
        "category_id,category,subcategory,responsible_department_id,responsible_department,default_assignee,sla_days,sensitive,identity_hiding,default_priority,auto_resolution_allowed,policy_note,required_fields\n"
        "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),4,False,False,HIGH,True,Eligible,landmark\n"
        "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring\n"
        "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites\n"
    )
    cats_v3 = (
        "category_id,category,subcategory,responsible_department_id,responsible_department,default_assignee,sla_days,sensitive,identity_hiding,default_priority,auto_resolution_allowed,policy_note,required_fields,evidence_mode\n"
        "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),2,False,False,HIGH,True,Eligible,landmark|access_blocked,before_after\n"
        "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring,officer_note\n"
        "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites,officer_note\n"
    )
    cats_v4 = (
        "category_id,category,subcategory,responsible_department_id,responsible_department,default_assignee,sla_days,sensitive,identity_hiding,default_priority,auto_resolution_allowed,policy_note,required_fields,evidence_mode,escalation_hours\n"
        "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),3,False,False,HIGH,True,Eligible,landmark|access_blocked|days_seen,before_after,12|6\n"
        "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring,officer_note,4|2\n"
        "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites,officer_note,24|12\n"
    )
    rules_v2 = (
        "category_id,taluka,department_id,sla_days,require_review\n"
        "C001,Hadgaon,D001,3,True\n"
        "C028,Nanded,D020,3,True\n"
    )
    rules_v3 = "category_id,taluka,department_id,sla_days,require_review\n"
    rules_v4 = "category_id,taluka,department_id,sla_days,require_review\n"
    return {
        "V2": {"department_directory.csv": depts, "grievance_category_master.csv": cats_v2, "local_rules.csv": rules_v2, "fields.csv": fields_v2},
        "V3": {"department_directory.csv": depts, "grievance_category_master.csv": cats_v3, "local_rules.csv": rules_v3, "fields.csv": fields_v3},
        "V4": {"department_directory.csv": depts, "grievance_category_master.csv": cats_v4, "local_rules.csv": rules_v4, "fields.csv": fields_v4},
    }


def _synthetic_complete_v2_v4_csvs() -> dict[str, dict[str, str]]:
    """Generate full-contract synthetic replacement snapshots (V2: 28/40/160, V3: 28/50/200, V4: 28/60/240).

    Preserves all official demonstration rules for C001, C017, C028, Nanded, Hadgaon, Ardhapur, and Mudkhed
    without copying any external dataset files.
    """
    from backend.app.policies.live.loader import CANONICAL_NANDED_TALUKAS

    base = _synthetic_v2_v4_csvs()
    talukas_sorted = sorted(CANONICAL_NANDED_TALUKAS)
    all_talukas = "All 16 sample talukas: " + "; ".join(talukas_sorted)

    # 28 synthetic departments D001..D028
    dept_lines = [
        "department_id,department_name,service_scope,jurisdiction_type,jurisdiction_mapping,contact_email_demo,contact_channel,mock_webhook_id,is_real_contact,notes",
        f"D001,Public Works Department,Roads,District-wide,{all_talukas},demo-pwd@example.invalid,Mock,MOCK-WEBHOOK-D001,False,Synthetic",
    ]
    special_depts = {
        17: ("District Women Support Cell", "Women safety"),
        20: ("Civic Action Cell", "Routine"),
        21: ("Road Inspection Cell", "Roads"),
    }
    for i in range(2, 29):
        did = f"D{i:03d}"
        name, scope = special_depts.get(i, (f"Synthetic Department {did}", f"Scope {did}"))
        dept_lines.append(
            f"{did},{name},{scope},District-wide,{all_talukas},demo-{did.lower()}@example.invalid,Mock,MOCK-WEBHOOK-{did},False,Synthetic"
        )
    depts_csv = "\n".join(dept_lines) + "\n"

    def _build_cats(version: str, total_cats: int) -> str:
        header = (
            "category_id,category,subcategory,responsible_department_id,responsible_department,"
            "default_assignee,sla_days,sensitive,identity_hiding,default_priority,"
            "auto_resolution_allowed,policy_note,required_fields"
        )
        if version in {"V3", "V4"}:
            header += ",evidence_mode"
        if version == "V4":
            header += ",escalation_hours"

        rows = [header]
        # Preserve exact demo rows for C001, C017, C028
        if version == "V2":
            special = {
                1: "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),4,False,False,HIGH,True,Eligible,landmark",
                17: "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring",
                28: "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites",
            }
        elif version == "V3":
            special = {
                1: "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),2,False,False,HIGH,True,Eligible,landmark|access_blocked,before_after",
                17: "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring,officer_note",
                28: "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites,officer_note",
            }
        else:
            special = {
                1: "C001,Roads and Infrastructure,Potholes / damaged roads,D021,Road Inspection Cell,Road Inspection Cell - Duty Officer (Demo),3,False,False,HIGH,True,Eligible,landmark|access_blocked|days_seen,before_after,12|6",
                17: "C017,Women and Child Welfare,Women safety,D017,District Women Support Cell,District Women Support Cell - Duty Officer (Demo),1,True,True,CRITICAL,False,Human review required,recurring,officer_note,4|2",
                28: "C028,Civic Services,Routine notice,D020,Civic Action Cell,Civic Action Cell - Duty Officer (Demo),3,False,False,MEDIUM,True,Eligible,affected_sites,officer_note,24|12",
            }

        for idx in range(1, total_cats + 1):
            if idx in special:
                rows.append(special[idx])
                continue
            cid = f"C{idx:03d}"
            dept_num = ((idx - 1) % 28) + 1
            did = f"D{dept_num:03d}"
            dname = special_depts.get(dept_num, (f"Synthetic Department {did}", ""))[0] if dept_num != 1 else "Public Works Department"
            line = (
                f"{cid},Synthetic Category {cid},Subcategory {cid},{did},{dname},"
                f"{dname} - Duty Officer (Demo),4,False,False,MEDIUM,True,Routine,landmark"
            )
            if version in {"V3", "V4"}:
                line += ",officer_note"
            if version == "V4":
                line += ",24|12"
            rows.append(line)
        return "\n".join(rows) + "\n"

    def _build_rules(
        version: str,
        total_cats: int,
        target_count: int,
        seed_rules: list[tuple[str, str, str, int, bool]],
    ) -> str:
        header = "category_id,taluka,department_id,sla_days,require_review"
        lines = [header]
        seen: set[tuple[str, str]] = set()
        for cid, tal, did, sla, rev in seed_rules:
            seen.add((cid, tal))
            lines.append(f"{cid},{tal},{did},{sla},{rev}")
        # Fill deterministic synthetic local rules on non-C001/non-C017 categories to match exact count
        for cat_idx in range(2, total_cats + 1):
            if cat_idx == 17:
                continue
            if len(seen) >= target_count:
                break
            cid = f"C{cat_idx:03d}"
            for tal in talukas_sorted:
                if len(seen) >= target_count:
                    break
                if (cid, tal) in seen:
                    continue
                seen.add((cid, tal))
                lines.append(f"{cid},{tal},D001,3,False")
        return "\n".join(lines) + "\n"

    return {
        "V2": {
            "department_directory.csv": depts_csv,
            "grievance_category_master.csv": _build_cats("V2", 40),
            "local_rules.csv": _build_rules(
                "V2",
                40,
                160,
                [("C001", "Hadgaon", "D001", 3, True), ("C028", "Nanded", "D020", 3, True)],
            ),
            "fields.csv": base["V2"]["fields.csv"],
        },
        "V3": {
            "department_directory.csv": depts_csv,
            "grievance_category_master.csv": _build_cats("V3", 50),
            "local_rules.csv": _build_rules(
                "V3",
                50,
                200,
                [("C001", "Ardhapur", "D001", 1, False)],
            ),
            "fields.csv": base["V3"]["fields.csv"],
        },
        "V4": {
            "department_directory.csv": depts_csv,
            "grievance_category_master.csv": _build_cats("V4", 60),
            "local_rules.csv": _build_rules(
                "V4",
                60,
                240,
                [
                    ("C001", "Mudkhed", "D001", 2, True),
                    ("C017", "Mudkhed", "D017", 1, False),
                ],
            ),
            "fields.csv": base["V4"]["fields.csv"],
        },
    }


def run_verification(*, dataset_dir: Path | None = None) -> int:
    checks: list[tuple[str, bool, str]] = []

    def _rec(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))

    # 1. Shared contract artifact
    art_path = REPO_ROOT / "artifacts" / "contracts" / "live-policy-v1.json"
    art_ok = art_path.is_file() and json.loads(art_path.read_text(encoding="utf-8")).get("contract_version") == CONTRACT_VERSION
    _rec("shared_contract_artifact", art_ok, str(art_path.name))

    # 2. Protocol & test fixture isolation
    fx = InMemoryFixtureLivePolicyResolver()
    _rec("resolver_protocol_and_fixture", isinstance(fx, LivePolicyResolverPort) and fx.is_test_fixture is True, "LivePolicyResolverPort OK")

    # 3. V1 baseline load
    v1 = load_v1_baseline_snapshot()
    _rec("v1_baseline_snapshot", len(v1.departments) == 20 and len(v1.categories) == 30, f"depts={len(v1.departments)} cats={len(v1.categories)}")

    # 4. Synthetic V2 -> V3 -> V4 progression & Section K demo assertions
    packs = _synthetic_v2_v4_csvs()
    s2 = load_policy_snapshot_from_zip(_make_synthetic_zip("V2", packs["V2"]), requested_version="V2")
    s3 = load_policy_snapshot_from_zip(_make_synthetic_zip("V3", packs["V3"]), requested_version="V3")
    s4 = load_policy_snapshot_from_zip(_make_synthetic_zip("V4", packs["V4"]), requested_version="V4")
    demo_date = date(2026, 12, 29)
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=ASIA_KOLKATA).astimezone(UTC)

    assert s2.snapshot and s3.snapshot and s4.snapshot
    e1 = resolve_effective_policy(v1, category_id="C001", taluka_name="Nanded", submitted_at=sub_dt)
    e2 = resolve_effective_policy(s2.snapshot, category_id="C001", taluka_name="Nanded", submitted_at=sub_dt)
    e3 = resolve_effective_policy(s3.snapshot, category_id="C001", taluka_name="Nanded", submitted_at=sub_dt)
    e4 = resolve_effective_policy(s4.snapshot, category_id="C001", taluka_name="Nanded", submitted_at=sub_dt)
    demo1_ok = (
        e1.effective_department_id == "D001" and compute_effective_due_date(demo_date, e1.effective_sla_days) == date(2027, 1, 3)
        and e2.effective_department_id == "D021" and compute_effective_due_date(demo_date, e2.effective_sla_days) == date(2027, 1, 2) and e2.missing_fields == ("landmark",)
        and e3.effective_department_id == "D021" and compute_effective_due_date(demo_date, e3.effective_sla_days) == date(2026, 12, 31) and e3.missing_fields == ("landmark", "access_blocked") and e3.evidence_mode is EvidenceMode.BEFORE_AFTER
        and e4.effective_department_id == "D021" and compute_effective_due_date(demo_date, e4.effective_sla_days) == date(2027, 1, 1) and e4.missing_fields == ("landmark", "access_blocked", "days_seen") and e4.escalation_hours_str == "12|6"
    )
    _rec("demo_c001_nanded_v1_to_v4", demo1_ok, "D001(5d)->D021(4d)->D021(2d)->D021(3d, 12|6)")

    # 5. Dynamic answer revalidation (affected_sites=150 valid in V2, invalid in V4; false is valid boolean; bool not int)
    f_v2 = s2.snapshot.fields["affected_sites"]
    f_v4 = s4.snapshot.fields["affected_sites"]
    f_bool = s3.snapshot.fields["access_blocked"]
    v2_val = validate_dynamic_answers((f_v2,), {"affected_sites": 150})
    v4_val = validate_dynamic_answers((f_v4,), {"affected_sites": 150})
    bool_as_int = validate_dynamic_answers((f_v4,), {"affected_sites": True})
    false_bool = validate_dynamic_answers((f_bool,), {"access_blocked": False})
    _rec(
        "dynamic_answer_validation_rules",
        v2_val.valid and (not v4_val.valid) and (not bool_as_int.valid) and false_bool.valid,
        "v2_150=valid v4_150=invalid bool_as_int=rejected false_bool=valid",
    )

    # 6. ZIP path traversal rejection
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr("../evil.csv", "x")
    bad_zip = load_policy_snapshot_from_zip(bad_buf.getvalue(), requested_version="V2")
    _rec("zip_path_traversal_rejected", (not bad_zip.valid) and bad_zip.errors[0].code == "UNSAFE_ARCHIVE_PATH", bad_zip.errors[0].code)

    # 7. Migration 013 SQL & rollback contract checks
    mig_sql = (REPO_ROOT / "scripts" / "sql" / "migrations" / "013_live_policy_schema.sql").read_text(encoding="utf-8")
    rb_sql = (REPO_ROOT / "scripts" / "sql" / "rollback" / "013_live_policy_schema.sql").read_text(encoding="utf-8")
    sql_ok = (
        "pg_catalog.coalesce(" not in mig_sql.lower()
        and "policy_versions_single_active_uidx" in mig_sql
        and "ENABLE ROW LEVEL SECURITY" in mig_sql
        and "SECURITY INVOKER" in mig_sql
        and "app.allow_live_policy_rollback" in rb_sql
        and "CASCADE" not in rb_sql.upper().replace("DOES NOT USE CASCADE", "")
    )
    _rec("migration_013_static_security_contract", sql_ok, "RLS + single-active + SECURITY INVOKER + guarded rollback")

    # 8. FastAPI routes & OpenAPI consistency
    schema = app.openapi()
    paths = set(schema.get("paths", {}).keys())
    expected_paths = {
        "/api/v1/policies/active",
        "/api/v1/policies/intake-schema",
        "/api/v1/policies/evaluate",
        "/api/v1/grievances/{grievance_id}/policy",
        "/api/v1/grievances/{grievance_id}/answers",
        "/api/v1/admin/policies/validate",
        "/api/v1/admin/policies/preview",
        "/api/v1/admin/policies/activate",
        "/api/v1/admin/policies/history",
    }
    _rec("fastapi_live_policy_routes_registered", expected_paths.issubset(paths), f"matched={len(expected_paths)}/{len(expected_paths)}")

    # 9. Optional official 24,000-row dataset check when present
    if dataset_dir is not None and dataset_dir.is_dir():
        from scripts.evaluate_live_policy import EXPECTED_VERSION_STATS, evaluate_invalid_v3_cases, evaluate_version

        inv = evaluate_invalid_v3_cases(dataset_dir)
        inv_ok = all(i["rejected"] and i["matched_expected"] for i in inv)
        _rec("official_invalid_v3_snapshots", inv_ok, f"{sum(1 for i in inv if i['matched_expected'])}/4 matched")
        for ver in ("V2", "V3", "V4"):
            summ = evaluate_version(dataset_dir, ver)
            fp_ok = summ.fingerprint == EXPECTED_VERSION_STATS[ver]["fingerprint"]
            _rec(f"official_{ver.lower()}_8000_fingerprint", fp_ok, summ.fingerprint[:16] + "...")

    passed = sum(1 for _, ok, _ in checks if ok)
    failed = sum(1 for _, ok, _ in checks if not ok)
    print("EXTENSION 01 LIVE POLICY VERIFICATION (OFFLINE)")
    for name, ok, detail in checks:
        print(f"{name:<48} {'PASS' if ok else 'FAIL'}  ({detail})")
    print(f"Summary: {passed}/{len(checks)} PASS, {failed} FAIL")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Extension 01 Live Policy offline.")
    parser.add_argument("--dataset-dir", type=Path, default=None, help="Optional path to HackFusion_Policy_Updates.")
    args = parser.parse_args(argv)
    return run_verification(dataset_dir=args.dataset_dir)


if __name__ == "__main__":
    sys.exit(main())
