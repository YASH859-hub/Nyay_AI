"""Offline regression tests for Extension 06: Recurring hotspots & root causes."""
from __future__ import annotations

from backend.app.intelligence.incidents.hotspots import analyze_recurring_hotspots


def _rec(
    gid: str,
    *,
    category_id: str = "C003",
    department_id: str = "D002",
    taluka: str = "Nanded",
    locality: str = "Shivaji Nagar",
    submitted_at: str = "2026-06-01",
    status: str = "SUBMITTED",
    resolved_at: str | None = None,
    sensitive: bool = False,
    identity_hiding: bool = False,
    citizen_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    return {
        "grievance_id": gid,
        "category_id": category_id,
        "department_id": department_id,
        "taluka_name": taluka,
        "locality": locality,
        "submitted_at": submitted_at,
        "status": status,
        "resolved_at": resolved_at,
        "is_sensitive": sensitive,
        "identity_hiding": identity_hiding,
        "citizen_id": citizen_id,
        "idempotency_key": idempotency_key,
    }


def test_five_reports_same_day_leak_classified_as_single_incident() -> None:
    records = [
        _rec(f"G-TODAY-{i}", submitted_at="2026-06-01")
        for i in range(1, 6)
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "SINGLE_INCIDENT_MULTIPLE_REPORTS"
    assert len(result.episodes) == 1
    assert result.episodes[0].report_count == 5
    assert result.hotspot_localities == ()
    assert result.preventive_inspections == ()
    assert result.requires_human_review is True


def test_three_separate_leaks_after_repairs_classified_as_recurring_hotspot() -> None:
    records = [
        _rec("G-JAN", submitted_at="2026-01-10", status="RESOLVED", resolved_at="2026-01-13"),
        _rec("G-MAR", submitted_at="2026-03-08", status="CLOSED", resolved_at="2026-03-11"),
        _rec("G-MAY", submitted_at="2026-05-14", status="SUBMITTED"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "RECURRING_HOTSPOT"
    assert len(result.episodes) == 3
    assert result.episodes[0].was_repaired is True
    assert result.episodes[1].was_repaired is True
    assert len(result.hotspot_localities) == 1
    assert len(result.possible_root_causes) == 1
    assert "uncertainty" in result.possible_root_causes[0].uncertainty_note.lower() or "field inspection" in result.possible_root_causes[0].uncertainty_note.lower()
    assert len(result.preventive_inspections) == 1
    assert result.preventive_inspections[0].requires_officer_review is True
    assert result.preventive_inspections[0].auto_dispatched is False
    assert {r.grievance_id for r in result.supporting_references} == {"G-JAN", "G-MAR", "G-MAY"}


def test_similar_complaints_in_unrelated_localities_remain_separate() -> None:
    records = [
        _rec("G-LOC-A", locality="Shivaji Nagar", submitted_at="2026-06-01"),
        _rec("G-LOC-B", locality="Vazirabad", submitted_at="2026-06-02"),
        _rec("G-LOC-C", locality="Cidco Sector 3", submitted_at="2026-06-03"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "SEPARATE_INCIDENTS"
    assert len(result.episodes) == 3
    assert result.hotspot_localities == ()


def test_cross_category_water_leak_and_road_repair_linked() -> None:
    records = [
        _rec("G-PIPE-1", category_id="C003", department_id="D002", submitted_at="2026-01-05", status="RESOLVED", resolved_at="2026-01-08"),
        _rec("G-ROAD-1", category_id="C001", department_id="D001", submitted_at="2026-02-20", status="RESOLVED", resolved_at="2026-02-25"),
        _rec("G-PIPE-2", category_id="C003", department_id="D002", submitted_at="2026-04-12", status="SUBMITTED"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "RECURRING_HOTSPOT"
    assert len(result.cross_category_links) == 1
    link = result.cross_category_links[0]
    assert set(link.category_ids) == {"C001", "C003"}
    assert result.possible_root_causes[0].cross_category_supported is True
    assert set(result.preventive_inspections[0].recommended_departments) >= {"D001", "D002"}


def test_duplicate_retries_and_privacy_exclusions() -> None:
    records = [
        _rec("G-1", submitted_at="2026-06-01", citizen_id="CIT-1", idempotency_key="KEY-1"),
        _rec("G-1-RETRY", submitted_at="2026-06-01", citizen_id="CIT-1", idempotency_key="KEY-1"),
        _rec("G-SENS", submitted_at="2026-06-01", sensitive=True),
        _rec("G-HID", submitted_at="2026-06-01", identity_hiding=True),
        _rec("G-OTHER-DEPT", department_id="D005", submitted_at="2026-06-01"),
    ]
    result = analyze_recurring_hotspots(
        records,
        allowed_departments=frozenset({"D002"}),
        include_sensitive=False,
    )
    assert result.excluded_retry_ids == ("G-1-RETRY",)
    assert result.privacy_excluded_count == 3
    ref_ids = {r.grievance_id for r in result.supporting_references}
    assert ref_ids == {"G-1"}


def test_locality_normalization_matches_punctuation_and_case() -> None:
    records = [
        _rec("G-N1", locality="Shivaji Nagar,", submitted_at="2026-01-05", status="RESOLVED", resolved_at="2026-01-07"),
        _rec("G-N2", locality="  shivaji   nagar  ", submitted_at="2026-03-10", status="SUBMITTED"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "RECURRING_HOTSPOT"
    assert len(result.episodes) == 2
    assert len(result.hotspot_localities) == 1


def test_missing_locality_never_merges_into_false_hotspot() -> None:
    records = [
        _rec("G-U1", locality="", submitted_at="2026-01-05", status="RESOLVED", resolved_at="2026-01-07"),
        _rec("G-U2", locality="", submitted_at="2026-03-10", status="SUBMITTED"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "SEPARATE_INCIDENTS"
    assert result.hotspot_localities == ()
    assert result.preventive_inspections == ()


def test_two_open_unrepaired_reports_do_not_trigger_false_hotspot() -> None:
    records = [
        _rec("G-O1", submitted_at="2026-06-01", status="SUBMITTED"),
        _rec("G-O2", submitted_at="2026-06-17", status="IN_PROGRESS"),
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "SINGLE_INCIDENT_MULTIPLE_REPORTS"
    assert len(result.episodes) == 1
    assert result.hotspot_localities == ()


def test_missing_privacy_flags_fail_closed() -> None:
    records = [
        {
            "grievance_id": "G-MISSING-FLAGS",
            "category_id": "C003",
            "department_id": "D002",
            "taluka_name": "Nanded",
            "locality": "Shivaji Nagar",
            "submitted_at": "2026-06-01",
            "status": "SUBMITTED",
        }
    ]
    result = analyze_recurring_hotspots(records)
    assert result.classification == "INSUFFICIENT_DATA"
    assert result.privacy_excluded_count == 1
    assert result.supporting_references == ()



def test_e06_redacts_pii_in_locality_and_enforces_caller_scope() -> None:
    from uuid import uuid4
    import pytest
    from backend.app.core.exceptions import AuthorizationError
    from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
    from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage

    recs = [
        {
            "grievance_id": "G-PII-1",
            "category_id": "C003",
            "department_id": "D002",
            "taluka_name": "Nanded",
            "locality": "Shivaji Nagar call 9876543210 ramesh@example.com",
            "submitted_at": "2026-01-10",
            "status": "RESOLVED",
            "resolved_at": "2026-01-12",
            "is_sensitive": False,
            "identity_hiding": False,
        },
        {
            "grievance_id": "G-PII-2",
            "category_id": "C003",
            "department_id": "D002",
            "taluka_name": "Nanded",
            "locality": "Shivaji Nagar call 9876543210 ramesh@example.com",
            "submitted_at": "2026-03-10",
            "status": "SUBMITTED",
            "is_sensitive": False,
            "identity_hiding": False,
        },
    ]

    citizen = AuthenticatedUserContext(
        user_id=uuid4(),
        display_name="Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
    )
    with pytest.raises(AuthorizationError):
        analyze_recurring_hotspots(recs, caller=citizen)

    wrong_dept_officer = AuthenticatedUserContext(
        user_id=uuid4(),
        display_name="Road Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),
        ),
    )
    scoped_empty = analyze_recurring_hotspots(recs, caller=wrong_dept_officer)
    assert scoped_empty.classification == "INSUFFICIENT_DATA"
    assert scoped_empty.supporting_references == ()

    water_officer = AuthenticatedUserContext(
        user_id=uuid4(),
        display_name="Water Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )
    res = analyze_recurring_hotspots(recs, caller=water_officer)
    assert res.classification == "RECURRING_HOTSPOT"
    for ref in res.supporting_references:
        assert "9876543210" not in ref.locality
        assert "ramesh@example.com" not in ref.locality
    for insp in res.preventive_inspections:
        assert "9876543210" not in insp.inspection_scope
        assert "ramesh@example.com" not in insp.inspection_scope



def test_exp1_invalid_hotspot_thresholds_rejected() -> None:
    import pytest

    rec = _rec("G-ONE", submitted_at="2026-06-01")
    for kwargs in (
        {"min_hotspot_episodes": 1, "require_prior_repair": False},
        {"min_hotspot_episodes": 0},
        {"episode_window_days": 0},
        {"recurrence_gap_days": -1},
        {"open_episode_window_days": 0},
        {"min_hotspot_episodes": True},
    ):
        with pytest.raises(ValueError):
            analyze_recurring_hotspots([rec], **kwargs)  # type: ignore[arg-type]


def test_exp2_case_insensitive_taluka_and_department_bucketing() -> None:
    records = [
        _rec(
            "G-C1",
            taluka="Nanded",
            department_id="D002",
            submitted_at="2026-01-10",
            status="RESOLVED",
            resolved_at="2026-01-12",
        ),
        _rec(
            "G-C2",
            taluka="nanded",
            department_id="d002",
            submitted_at="2026-03-10",
            status="SUBMITTED",
        ),
    ]
    res = analyze_recurring_hotspots(
        records,
        allowed_departments=frozenset({"D002"}),
        allowed_talukas=frozenset({"NANDED"}),
    )
    assert res.classification == "RECURRING_HOTSPOT"
    assert len(res.episodes) == 2
    assert len(res.hotspot_localities) == 1


def test_exp3_and_exp4_master_sensitive_category_and_include_sensitive_blocked() -> None:
    import pytest

    # EXP-3: C030 is sensitive in current master CSV even if record-level flags are False
    c030_records = [
        _rec("G-C030-1", category_id="C030", department_id="D017", submitted_at="2026-01-10", status="RESOLVED", resolved_at="2026-01-12"),
        _rec("G-C030-2", category_id="C030", department_id="D017", submitted_at="2026-03-10", status="SUBMITTED"),
    ]
    res = analyze_recurring_hotspots(c030_records)
    assert res.classification == "INSUFFICIENT_DATA"
    assert res.privacy_excluded_count == 2
    assert res.supporting_references == ()

    # EXP-4: include_sensitive=True is strictly forbidden for hotspot aggregation
    with pytest.raises(ValueError, match="Sensitive"):
        analyze_recurring_hotspots(c030_records, include_sensitive=True)


def test_exp8_undated_repaired_legacy_record_sorts_by_resolution_date() -> None:
    records = [
        {
            "grievance_id": "G-UNDATED-REP",
            "category_id": "C003",
            "department_id": "D002",
            "taluka_name": "Nanded",
            "locality": "Shivaji Nagar",
            "submitted_at": None,
            "status": "RESOLVED",
            "resolved_at": "2026-01-10",
            "is_sensitive": False,
            "identity_hiding": False,
        },
        _rec("G-MAY-NEW", submitted_at="2026-05-10", status="SUBMITTED"),
    ]
    res = analyze_recurring_hotspots(records)
    assert res.classification == "RECURRING_HOTSPOT"
    assert len(res.episodes) == 2


def test_e06_fastapi_endpoint_auth_and_openapi(monkeypatch) -> None:
    from unittest.mock import MagicMock
    from uuid import uuid4
    from fastapi.testclient import TestClient

    from backend.app.api.auth_dependencies import get_identity_repository, require_active_user
    from backend.app.api.dependencies import get_reference_db
    from backend.app.api.v1 import hotspots as hs_router
    from backend.app.main import app
    from backend.app.schemas.auth import AuthenticatedUserContext
    from backend.app.schemas.hotspots import HotspotAnalysisResponse
    from backend.app.schemas.identity import PlatformRole, PreferredLanguage

    def _fake_db():
        yield MagicMock()

    prev = dict(app.dependency_overrides)
    app.dependency_overrides[get_reference_db] = _fake_db
    app.dependency_overrides[get_identity_repository] = lambda: MagicMock()
    try:
        client = TestClient(app)
        spec = client.get("/openapi.json").json()
        assert "/api/v1/staff/analytics/hotspots" in spec["paths"]
        assert {"HTTPBearer": []} in spec["paths"]["/api/v1/staff/analytics/hotspots"]["get"].get("security", [])

        # Unauthenticated -> 401
        assert client.get("/api/v1/staff/analytics/hotspots").status_code == 401

        # Citizen -> 403
        app.dependency_overrides[require_active_user] = lambda: AuthenticatedUserContext(
            user_id=uuid4(),
            display_name="Citizen",
            platform_role=PlatformRole.CITIZEN,
            preferred_language=PreferredLanguage.ENGLISH,
            is_active=True,
        )
        assert client.get("/api/v1/staff/analytics/hotspots").status_code == 403

        # Admin -> 200
        expected = HotspotAnalysisResponse(
            classification="INSUFFICIENT_DATA",
            episodes=(),
            hotspot_localities=(),
            cross_category_links=(),
            possible_root_causes=(),
            uncertainty_explanation="No records.",
            preventive_inspections=(),
            supporting_references=(),
            excluded_retry_ids=(),
            privacy_excluded_count=0,
            requires_human_review=True,
        )
        monkeypatch.setattr(
            hs_router.HotspotAnalyticsService,
            "analyze",
            lambda self, user, **kw: expected,
        )
        app.dependency_overrides[require_active_user] = lambda: AuthenticatedUserContext(
            user_id=uuid4(),
            display_name="Admin",
            platform_role=PlatformRole.ADMIN,
            preferred_language=PreferredLanguage.ENGLISH,
            is_active=True,
        )
        resp = client.get("/api/v1/staff/analytics/hotspots?taluka_name=Nanded&min_hotspot_episodes=2")
        assert resp.status_code == 200
        assert resp.json()["classification"] == "INSUFFICIENT_DATA"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)


def test_e06_hotspots_dependency_injects_live_policy_resolver() -> None:
    """Verify E06 hotspots API wires the active E01 DatabaseLivePolicyResolver."""
    from unittest.mock import MagicMock
    from backend.app.api.v1.hotspots import get_hotspots_service
    from backend.app.services.live_policy import DatabaseLivePolicyResolver

    service = get_hotspots_service(session=MagicMock())
    assert isinstance(service._policy, DatabaseLivePolicyResolver)
