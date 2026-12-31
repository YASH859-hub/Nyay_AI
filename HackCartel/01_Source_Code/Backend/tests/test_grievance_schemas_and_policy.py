from __future__ import annotations

from datetime import UTC, datetime, timedelta
import uuid

from pydantic import ValidationError
import pytest

from backend.app.repositories.grievance import GrievanceProjectionRow
from backend.app.schemas.category import CategoryPolicyContext, CategoryRoutingContext
from backend.app.schemas.department import DepartmentSummary
from backend.app.schemas.grievance import (
    CitizenGrievanceDetail,
    GrievanceCreateRequest,
    GrievancePriority,
    GrievanceStatus,
    Preview,
    StaffGrievanceDetail,
    StaffGrievanceQueueItem,
    normalize_idempotency_key_header,
    normalize_tracking_number,
)
from backend.app.schemas.grievance_event import (
    GrievanceEventType,
    sanitize_event_metadata,
)
from backend.app.services.grievance_policy import (
    ALLOWED_STATUS_TRANSITIONS,
    compute_request_fingerprint,
    compute_sla_due_at,
    compute_sla_metrics,
    derive_submission_policy,
    effective_privacy_flags,
    generate_tracking_number,
)


def test_unicode_multilingual_validation_and_preview_preservation():
    preview = Preview(category_id="C028", confidence=0.95, survival_risk=False)
    assert preview.category_id == "C028"

    mr = GrievanceCreateRequest(
        title="  रस्त्यावर मोठे खड्डे  ",
        description="शाळेजवळील मुख्य रस्त्यावर मोठे खड्डे पडले आहेत.\nत्वरित दुरुस्ती आवश्यक आहे.",
        category_id=" C001 ",
        taluka_name=" Nanded ",
        original_language="mr",
        location_description="  शाळेच्या प्रवेशद्वाराजवळ  ",
    )
    hi = GrievanceCreateRequest(
        title="सड़क पर गहरे गड्ढे हैं",
        description="स्कूल के सामने मुख्य सड़क पर गहरे गड्ढे हैं, कृपया तुरंत मरम्मत करें।",
        category_id="C001",
        taluka_name="Nanded",
        original_language="hi",
        location_description="   ",
    )
    assert mr.title == "रस्त्यावर मोठे खड्डे"
    assert "\n" in mr.description
    assert mr.category_id == "C001"
    assert mr.taluka_name == "Nanded"
    assert mr.location_description == "शाळेच्या प्रवेशद्वाराजवळ"
    assert hi.location_description is None
    assert "खड्डे" not in repr(mr)


@pytest.mark.parametrize(
    "bad_fields",
    [
        {"title": "   "},
        {"title": "abc"},
        {"title": "A" * 201},
        {"title": "Bad\nNewlineTitle"},
        {"description": "   \n  "},
        {"description": "Too short"},
        {"description": "X" * 5001},
        {"original_language": "fr"},
        {"citizen_id": str(uuid.uuid4())},
        {"user_id": str(uuid.uuid4())},
        {"department_id": "D002"},
        {"assigned_officer_id": str(uuid.uuid4())},
        {"priority": "CRITICAL"},
        {"status": "RESOLVED"},
        {"sla_days": 1},
        {"sla_due_at": datetime.now(UTC).isoformat()},
        {"submitted_at": datetime.now(UTC).isoformat()},
        {"created_at": datetime.now(UTC).isoformat()},
        {"tracking_number": "NYAY-2026-FAKE12345678"},
        {"is_sensitive": False},
        {"identity_hiding": False},
        {"auto_resolution_allowed": True},
        {"submission_channel": "VOICE"},
        {"event_history": []},
    ],
)
def test_grievance_create_request_rejects_invalid_and_server_controlled_fields(bad_fields):
    base = {
        "title": "Valid civic grievance title",
        "description": "Valid grievance description with enough detail.",
        "category_id": "C001",
        "taluka_name": "Nanded",
        "original_language": "en",
    }
    base.update(bad_fields)
    with pytest.raises(ValidationError):
        GrievanceCreateRequest(**base)


def test_idempotency_and_tracking_validators():
    uid = uuid.uuid4()
    assert normalize_idempotency_key_header(str(uid)) == uid
    for bad in ("", "not-a-uuid", f" {uid}", f"{uid}\n"):
        with pytest.raises(ValueError):
            normalize_idempotency_key_header(bad)

    assert normalize_tracking_number(" nyay-2026-abcd1234efgh ") == "NYAY-2026-ABCD1234EFGH"
    with pytest.raises(ValueError):
        normalize_tracking_number("BAD-TRACK-123")


def test_sla_calculation_ist_year_tracking_and_fingerprint_stability():
    # Dec 31 2025 19:00 UTC == Jan 1 2026 00:30 IST
    ts = datetime(2025, 12, 31, 19, 0, 0, tzinfo=UTC)
    tracking = generate_tracking_number(ts)
    assert tracking.startswith("NYAY-2026-")
    assert len(tracking) == len("NYAY-2026-XXXXXXXXXXXX")

    due = compute_sla_due_at(ts, 5)
    assert compute_sla_metrics(status="SUBMITTED", sla_due_at=due, now=due) == (False, 0)
    assert compute_sla_metrics(
        status="SUBMITTED",
        sla_due_at=due,
        now=due + timedelta(microseconds=1),
    ) == (True, 0)
    assert compute_sla_metrics(
        status="RESOLVED",
        sla_due_at=due,
        now=due + timedelta(days=2),
    ) == (False, 0)

    req1 = GrievanceCreateRequest(
        title="Potholes near school",
        description="Large potholes causing traffic issues.",
        category_id="C001",
        taluka_name="nanded",
        original_language="en",
    )
    req2 = GrievanceCreateRequest(
        title="  Potholes near school  ",
        description="  Large potholes causing traffic issues.  ",
        category_id="C001",
        taluka_name="Nanded",
        original_language="en",
    )
    assert compute_request_fingerprint(req1) == compute_request_fingerprint(req2)


def test_policy_derivation_and_stricter_privacy_evaluation():
    dept = DepartmentSummary(
        department_id="D017",
        department_name="District Women Support Cell",
        service_scope="District",
        jurisdiction_type="District-wide",
        jurisdiction_mapping="All 16 talukas",
    )
    policy_ctx = CategoryPolicyContext(
        category_id="C017",
        responsible_department_id="D017",
        sla_days=1,
        default_priority="CRITICAL",
        sensitive=True,
        identity_hiding=True,
        auto_resolution_allowed=False,
        policy_note="Mandatory human review",
        is_auto_resolution_candidate=False,
    )
    routing_ctx = CategoryRoutingContext(
        category_id="C017",
        responsible_department_id="D017",
        responsible_department="District Women Support Cell",
        department=dept,
    )
    derived = derive_submission_policy(
        category_name="Women and Child Welfare",
        subcategory_name="Women safety",
        policy_context=policy_ctx,
        routing_context=routing_ctx,
    )
    assert derived.priority == GrievancePriority.CRITICAL
    assert derived.is_sensitive is True
    assert derived.identity_hiding is True
    assert derived.auto_resolution_allowed is False
    assert GrievanceStatus.ASSIGNED in ALLOWED_STATUS_TRANSITIONS[GrievanceStatus.SUBMITTED]

    now = datetime.now(UTC)
    row_relaxed_later = GrievanceProjectionRow(
        id=uuid.uuid4(),
        tracking_number="NYAY-2026-ABCDEF234567",
        title="Secret",
        description="Secret description",
        original_language="en",
        category_id="C017",
        category_name="Cat",
        subcategory_name="Sub",
        department_id="D017",
        department_name="Dept",
        taluka_name="Nanded",
        location_description="Loc",
        status="SUBMITTED",
        priority="CRITICAL",
        sla_days=1,
        sla_due_at=now + timedelta(days=1),
        is_sensitive=True,
        identity_hiding=True,
        auto_resolution_allowed=False,
        submission_channel="WEB",
        submitted_at=now,
        updated_at=now,
        version=1,
        idempotency_key=uuid.uuid4(),
        request_fingerprint="a" * 64,
        current_category_sensitive=False,
        current_category_identity_hiding=False,
        current_category_auto_resolution_allowed=True,
    )
    assert effective_privacy_flags(row_relaxed_later) == (True, True, False)

    row_hardened_later = GrievanceProjectionRow(
        id=uuid.uuid4(),
        tracking_number="NYAY-2026-ABCDEF234568",
        title="Now sensitive",
        description="Details",
        original_language="en",
        category_id="C001",
        category_name="Cat",
        subcategory_name="Sub",
        department_id="D001",
        department_name="Dept",
        taluka_name="Nanded",
        location_description="Loc",
        status="SUBMITTED",
        priority="HIGH",
        sla_days=5,
        sla_due_at=now + timedelta(days=5),
        is_sensitive=False,
        identity_hiding=False,
        auto_resolution_allowed=True,
        submission_channel="WEB",
        submitted_at=now,
        updated_at=now,
        version=1,
        idempotency_key=uuid.uuid4(),
        request_fingerprint="b" * 64,
        current_category_sensitive=True,
        current_category_identity_hiding=True,
        current_category_auto_resolution_allowed=False,
    )
    assert effective_privacy_flags(row_hardened_later) == (True, True, False)


def test_event_metadata_allowlist_and_response_projection_safety():
    safe = sanitize_event_metadata(
        GrievanceEventType.SUBMITTED,
        {"category_id": "C001", "department_id": "D001", "sla_days": 5, "is_sensitive": False},
    )
    assert safe["category_id"] == "C001"
    for bad_key in ("citizen_id", "description", "email", "authorization", "unknown_key"):
        with pytest.raises(ValueError):
            sanitize_event_metadata(GrievanceEventType.SUBMITTED, {bad_key: "secret"})

    assert "citizen_id" not in StaffGrievanceQueueItem.model_fields
    assert "citizen_id" not in StaffGrievanceDetail.model_fields
    assert "citizen_id" not in CitizenGrievanceDetail.model_fields
