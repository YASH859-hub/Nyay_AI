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
        _case("G1", "Ration shop closed", status="RESOLVED", priority="HIGH"),
        _case("G2", "Ration shop closed", status="RESOLVED", priority="MEDIUM"),
        _case("G3", "Ration shop closed", status="CLOSED", priority="LOW"),
    ])
    updated = apply_individual_dispute(
        group,
        disputed_grievance_id="G2",
        reopened_status="REOPENED",
        escalated_priority="CRITICAL",
    )
    by_id = {m.grievance_id: m for m in updated.members}
    assert by_id["G2"].reopened is True
    assert by_id["G2"].disputed is True
    assert by_id["G2"].status == "REOPENED"
    assert by_id["G2"].priority == "CRITICAL"
    # Siblings remain untouched.
    assert by_id["G1"].status == "RESOLVED" and by_id["G1"].priority == "HIGH" and by_id["G1"].reopened is False
    assert by_id["G3"].status == "CLOSED" and by_id["G3"].priority == "LOW" and by_id["G3"].reopened is False


def test_privacy_fail_closed_retry_exclusion_and_unconfigured_fallback():
    src = _case("G1", "Ration shop 12 closed", idempotency_key="idem-123")
    src["citizen_id"] = "cit-1"
    pool = [
        _case("G-SENS", "Ration shop 12 closed", sensitive=True),
        _case("G-MISSING", "Ration shop 12 closed", sensitive=None),
        _case("G-RETRY", "Ration shop 12 closed", idempotency_key="idem-123"),
        _case("G-DISTINCT", "Ration shop 12 closed, no wheat", idempotency_key="idem-999"),
    ]
    pool[2]["citizen_id"] = "cit-1"
    pool[3]["citizen_id"] = "cit-2"

    out = match_incident_candidates(src, pool)
    # Duplicate retry is excluded from active_candidates and group submission_count.
    assert [c["grievance_id"] for c in out["active_candidates"]] == ["G-DISTINCT"]
    assert [r["grievance_id"] for r in out["duplicate_retries"]] == ["G-RETRY"]
    assert out["group_proposal"]["submission_count"] == 2
    assert out["group_proposal"]["member_grievance_ids"] == ["G-DISTINCT", "G1"]
    assert out["group_proposal"]["duplicate_retry_count"] == 1
    assert out["group_proposal"]["excluded_retry_ids"] == ["G-RETRY"]

    unconfigured = match_incident_candidates(src, None)
    assert unconfigured["incident_matching_available"] is False
    assert unconfigured["active_candidates"] == []
    assert unconfigured["duplicate_retries"] == []


def test_phase_5c_operational_fields_statuses_auth_and_abstention():
    src = {
        "id": "uuid-src",
        "tracking_number": "NYAY-2026-SRC000000001",
        "citizen_id": "cit-a",
        "title": "Ration shop closed",
        "description": "Shop 12 closed without distributing wheat",
        "category_id": "C025",
        "department_id": "D015",
        "taluka_name": "Hadgaon",
        "location_description": "Ration Shop 12",
        "submitted_at": "2026-12-20T10:00:00+00:00",
        "status": "ASSIGNED",
        "priority": "HIGH",
        "is_sensitive": False,
        "identity_hiding": False,
    }
    pool = [
        {
            "id": "uuid-reopened",
            "citizen_id": "cit-b",
            "title": "Ration shop closed",
            "description": "Shop 12 closed without wheat distribution",
            "category_id": "C025",
            "department_id": "D015",
            "taluka_name": "Hadgaon",
            "location_description": "Ration Shop 12",
            "submitted_at": "2026-12-21T10:00:00+00:00",
            "status": "REOPENED",
            "priority": "HIGH",
            "is_sensitive": False,
            "identity_hiding": False,
        },
        {
            "id": "uuid-other-dept",
            "citizen_id": "cit-c",
            "title": "Ration shop closed",
            "description": "Shop 12 closed without wheat distribution",
            "category_id": "C025",
            "department_id": "D099",
            "taluka_name": "Hadgaon",
            "location_description": "Ration Shop 12",
            "submitted_at": "2026-12-21T10:00:00+00:00",
            "status": "IN_PROGRESS",
            "priority": "HIGH",
            "is_sensitive": False,
            "identity_hiding": False,
        },
        {
            "id": "uuid-sensitive",
            "citizen_id": "cit-d",
            "title": "Ration shop closed",
            "description": "Shop 12 closed without wheat distribution",
            "category_id": "C025",
            "department_id": "D015",
            "taluka_name": "Hadgaon",
            "location_description": "Ration Shop 12",
            "submitted_at": "2026-12-21T10:00:00+00:00",
            "status": "SUBMITTED",
            "priority": "HIGH",
            "is_sensitive": True,
            "identity_hiding": False,
        },
        {
            "id": "uuid-resolved",
            "citizen_id": "cit-e",
            "title": "Ration shop closed",
            "description": "Shop 12 closed without wheat distribution",
            "category_id": "C025",
            "department_id": "D015",
            "taluka_name": "Hadgaon",
            "location_description": "Ration Shop 12",
            "submitted_at": "2026-11-01T10:00:00+00:00",
            "resolved_at": "2026-11-05T10:00:00+00:00",
            "status": "CLOSED",
            "priority": "MEDIUM",
            "is_sensitive": False,
            "identity_hiding": False,
        },
    ]

    out = match_incident_candidates(
        src,
        pool,
        allowed_departments=frozenset({"D015"}),
        allowed_talukas=frozenset({"Hadgaon"}),
    )
    assert out["abstained"] is False
    assert [c["grievance_id"] for c in out["active_candidates"]] == ["uuid-reopened"]
    assert out["active_candidates"][0]["status"] == "REOPENED"
    assert [r["grievance_id"] for r in out["prior_resolved_occurrences"]] == ["uuid-resolved"]

    # Weak unrelated pool abstains cleanly.
    unrelated = [
        {
            "id": "uuid-noise",
            "title": "Streetlight flickering",
            "description": "Pole near park not turning on",
            "category_id": "C005",
            "department_id": "D015",
            "taluka_name": "Kinwat",
            "location_description": "Park gate",
            "submitted_at": "2026-10-01T10:00:00+00:00",
            "status": "SUBMITTED",
            "priority": "LOW",
            "is_sensitive": False,
            "identity_hiding": False,
        }
    ]
    abstain = match_incident_candidates(src, unrelated, allowed_departments=frozenset({"D015"}))
    assert abstain["abstained"] is True
    assert abstain["reason"] == "insufficient_evidence"
    assert abstain["active_candidates"] == []

    # Restricted source fails closed before scoring.
    redacted_src = dict(src, content_redacted=True)
    blocked = match_incident_candidates(redacted_src, pool, allowed_departments=frozenset({"D015"}))
    assert blocked["abstained"] is True
    assert blocked["reason"] == "source_restricted_or_unauthorized"
