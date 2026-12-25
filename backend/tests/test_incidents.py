"""Offline CI-safe unit tests for Agent 04 incident matching (P4 / D14 / D15 / D23 / T12 / T13 / T40 / T43)."""
from __future__ import annotations

from backend.app.intelligence.agents.incident import match_incident_candidates
from backend.app.intelligence.incidents.grouping import (
    apply_individual_dispute,
    build_incident_group_proposal,
)


def _case(
    gid: str,
    text: str,
    *,
    category_id: str = "C025",
    department_id: str = "D015",
    taluka: str = "Hadgaon",
    facility_name: str = "Ration Shop 12",
    submission_date: str = "2026-12-20",
    status: str = "Submitted",
    priority: str = "HIGH",
    sensitive: bool | None = False,
    identity_hiding: bool | None = False,
    resolution_date: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    rec = {
        "grievance_id": gid,
        "complaint_text_redacted": text,
        "category_id": category_id,
        "department_id": department_id,
        "broad_location_taluka": taluka,
        "facility_name": facility_name,
        "submission_date": submission_date,
        "status": status,
        "priority": priority,
    }
    if sensitive is not None:
        rec["sensitive"] = sensitive
    if identity_hiding is not None:
        rec["identity_hiding"] = identity_hiding
    if resolution_date is not None:
        rec["resolution_date"] = resolution_date
    if idempotency_key is not None:
        rec["idempotency_key"] = idempotency_key
    return rec


def test_t12_same_facility_taluka_window_proposes_review_group():
    src = _case("G1", "Ration shop 12 closed without distributing wheat", submission_date="2026-12-20")
    pool = [
        _case("G2", "Ration shop 12 closed, no wheat given today", submission_date="2026-12-21"),
        _case("G3", "No wheat distribution at ration shop 12", submission_date="2026-12-22"),
    ]
    out = match_incident_candidates(src, pool)
    assert out["incident_matching_available"] is True
    assert out["requires_human_review"] is True
    assert out["group_proposal"]["auto_merged"] is False
    assert out["group_proposal"]["preserves_individual_disputes"] is True
    assert out["group_proposal"]["member_grievance_ids"] == ["G1", "G2", "G3"]
    assert all(c["review_recommendation"] == "REVIEW_GROUP_CANDIDATE" for c in out["active_candidates"])


def test_t13_other_taluka_and_outside_window_stay_separate():
    src = _case("G1", "Ration shop closed without distributing wheat", submission_date="2026-12-20")
    pool = [
        _case("G-OTHER-TALUKA", "Ration shop closed without distributing wheat", taluka="Kinwat", facility_name="Ration Shop 44"),
        _case("G-OLD-ACTIVE", "Ration shop closed without distributing wheat", submission_date="2026-11-01"),
        _case("G-RESOLVED-PRIOR", "Ration shop closed without distributing wheat", status="Resolved", resolution_date="2026-11-15"),
    ]
    out = match_incident_candidates(src, pool, time_window_days=14)
    assert out["requires_human_review"] is False
    assert out["group_proposal"] is None
    assert all(c["review_recommendation"] == "KEEP_SEPARATE" for c in out["active_candidates"])
    # Resolved prior occurrence is separated for Raj's recurrence check.
    assert [r["grievance_id"] for r in out["prior_resolved_occurrences"]] == ["G-RESOLVED-PRIOR"]


def test_t40_volume_never_inflates_population_estimate():
    members = [_case(f"G{i}", "Minor street litter issue", priority="LOW") for i in range(10)]
    group = build_incident_group_proposal(members)
    assert group.submission_count == 10
    assert group.estimated_population is None
    assert group.auto_merged is False


def test_t43_disputing_one_child_preserves_siblings():
    group = build_incident_group_proposal([
        _case("G1", "Ration shop closed", status="Resolved", priority="HIGH"),
        _case("G2", "Ration shop closed", status="Resolved", priority="MEDIUM"),
        _case("G3", "Ration shop closed", status="Closed", priority="LOW"),
    ])
    updated = apply_individual_dispute(
        group,
        disputed_grievance_id="G2",
        reopened_status="Reopened",
        escalated_priority="CRITICAL",
    )
    by_id = {m.grievance_id: m for m in updated.members}
    assert by_id["G2"].reopened is True
    assert by_id["G2"].disputed is True
    assert by_id["G2"].status == "Reopened"
    assert by_id["G2"].priority == "CRITICAL"
    # Siblings remain untouched.
    assert by_id["G1"].status == "Resolved" and by_id["G1"].priority == "HIGH" and by_id["G1"].reopened is False
    assert by_id["G3"].status == "Closed" and by_id["G3"].priority == "LOW" and by_id["G3"].reopened is False


def test_privacy_fail_closed_retry_detection_and_unconfigured_fallback():
    src = _case("G1", "Ration shop 12 closed", idempotency_key="idem-123")
    pool = [
        _case("G-SENS", "Ration shop 12 closed", sensitive=True),
        _case("G-MISSING", "Ration shop 12 closed", sensitive=None),
        _case("G-RETRY", "Ration shop 12 closed", idempotency_key="idem-123"),
    ]
    out = match_incident_candidates(src, pool)
    assert [c["grievance_id"] for c in out["active_candidates"]] == ["G-RETRY"]
    assert out["active_candidates"][0]["is_possible_retry"] is True

    unconfigured = match_incident_candidates(src, None)
    assert unconfigured["incident_matching_available"] is False
    assert unconfigured["active_candidates"] == []
