"""Offline contract tests for Extension 01 shared contracts, schemas, and JSON examples."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from backend.app.policies.live import (
    ActivePolicySummary,
    DepartmentRoutingContext,
    DynamicAnswerValidationResult,
    DynamicFieldDefinition,
    DynamicFieldType,
    EffectivePolicy,
    EvidenceMode,
    FieldValidationCode,
    FieldValidationIssue,
    GrievancePolicyChangedEvent,
    InMemoryFixtureLivePolicyResolver,
    LivePolicyResolverPort,
    SlaEvidencePolicyContext,
    compute_policy_change_event_id,
)
from backend.app.schemas.live_policy import (
    ActivePolicyResponse,
    AdminPolicyActivateResponse,
    AdminPolicyHistoryResponse,
    AdminPolicyPreviewResponse,
    AdminPolicyValidateResponse,
    GrievanceAnswersPatchRequest,
    GrievanceAnswersPatchResponse,
    GrievancePolicyCitizenResponse,
    GrievancePolicyStaffResponse,
    PolicyEvaluateRequest,
    PolicyEvaluateResponse,
    PolicyIntakeSchemaResponse,
)

ARTIFACT_PATH = (
    Path(__file__).resolve().parents[2] / "artifacts" / "contracts" / "live-policy-v1.json"
)


def test_shared_contracts_import_is_lightweight_and_zero_side_effect():
    """Importing backend.app.policies.live must not load SQLAlchemy engines or AI packages."""
    code = (
        "import sys; "
        "import backend.app.policies.live as lp; "
        "assert 'sqlalchemy' not in sys.modules; "
        "assert 'psycopg' not in sys.modules; "
        "assert 'langgraph' not in sys.modules; "
        "assert 'httpx' not in sys.modules; "
        "assert lp.CONTRACT_VERSION == 'e01-live-policy-v1'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_dynamic_field_definition_constraints_and_strict_rejections():
    f_int = DynamicFieldDefinition(
        field_id="affected_sites",
        prompt="How many sites are affected?",
        type=DynamicFieldType.INTEGER,
        required=True,
        minimum=1,
        maximum=100,
    )
    assert f_int.minimum == 1 and f_int.maximum == 100

    f_enum = DynamicFieldDefinition(
        field_id="impact",
        prompt="How widespread is the issue?",
        type=DynamicFieldType.ENUM,
        required=True,
        options=("single", "street", "area", "district"),
    )
    assert f_enum.options == ("single", "street", "area", "district")

    with pytest.raises(ValidationError):
        DynamicFieldDefinition(
            field_id="bad_int",
            prompt="Missing bounds",
            type=DynamicFieldType.INTEGER,
        )

    with pytest.raises(ValidationError):
        DynamicFieldDefinition(
            field_id="bad_enum",
            prompt="Empty options",
            type=DynamicFieldType.ENUM,
            options=(),
        )

    with pytest.raises(ValidationError):
        DynamicFieldDefinition(
            field_id="bad_text",
            prompt="Text with bounds",
            type=DynamicFieldType.TEXT,
            minimum=1,
            maximum=5,
        )


def test_effective_policy_invariants_and_deven_raj_projections():
    now = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
    resolver = InMemoryFixtureLivePolicyResolver()
    assert isinstance(resolver, LivePolicyResolverPort)
    assert resolver.is_test_fixture is True

    eff = resolver.resolve_policy(
        category_id="C001",
        taluka_name="Nanded",
        submitted_at=now,
        answers={"landmark": "Central Bus Stand", "access_blocked": False, "days_seen": 3},
    )
    assert eff.requires_follow_up is False
    assert eff.missing_fields == ()
    assert eff.invalid_fields == ()
    assert eff.effective_deadline == now + timedelta(days=3)

    # Deven projection includes mock_webhook_id & effective_assignee
    deven_ctx = eff.to_department_routing_context()
    assert isinstance(deven_ctx, DepartmentRoutingContext)
    assert deven_ctx.mock_webhook_id == "MOCK-WEBHOOK-D021"
    assert deven_ctx.effective_department_id == "D021"

    # Raj projection includes evidence_mode & escalation windows
    raj_ctx = eff.to_sla_evidence_context()
    assert isinstance(raj_ctx, SlaEvidencePolicyContext)
    assert raj_ctx.evidence_mode is EvidenceMode.BEFORE_AFTER
    assert raj_ctx.supervisor_hours == 12
    assert raj_ctx.senior_officer_hours == 6

    # Citizen projections MUST NOT leak mock_webhook_id, effective_assignee, or review_reasons
    intake_resp = PolicyIntakeSchemaResponse.from_effective_policy(eff)
    eval_resp = PolicyEvaluateResponse.from_effective_policy(eff)
    for dumped in (intake_resp.model_dump(), eval_resp.model_dump()):
        assert "mock_webhook_id" not in dumped
        assert "effective_assignee" not in dumped
        assert "review_reasons" not in dumped

    # Protected category cannot be auto_resolution_eligible
    with pytest.raises(ValidationError):
        eff.model_copy(
            update={"sensitive": True, "identity_protected": True, "human_review_required": False}
        )
        EffectivePolicy.model_validate(
            {
                **eff.model_dump(),
                "sensitive": True,
                "identity_protected": True,
                "human_review_required": False,
                "auto_resolution_eligible": True,
            }
        )


def test_policy_change_event_id_is_deterministic_and_pii_free():
    gid = UUID("11111111-1111-4111-8111-111111111111")
    e1 = compute_policy_change_event_id(
        grievance_id=gid,
        previous_policy_revision="rev-v1",
        policy_revision="rev-v2",
    )
    e2 = compute_policy_change_event_id(
        grievance_id=gid,
        previous_policy_revision="rev-v1",
        policy_revision="rev-v2",
    )
    e3 = compute_policy_change_event_id(
        grievance_id=gid,
        previous_policy_revision="rev-v2",
        policy_revision="rev-v3",
    )
    assert e1 == e2
    assert e1 != e3

    event = GrievancePolicyChangedEvent(
        event_id=e1,
        grievance_id=gid,
        previous_policy_version="V1",
        policy_version="V2",
        previous_policy_revision="rev-v1",
        policy_revision="rev-v2",
        previous_department_id="D001",
        effective_department_id="D021",
        effective_deadline=datetime(2027, 1, 2, 10, 0, tzinfo=UTC),
        routing_changed=True,
        deadline_changed=True,
        review_changed=False,
        occurred_at=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
    )
    assert event.event_type == "GRIEVANCE_POLICY_CHANGED"


def test_machine_readable_contract_artifact_examples_validate_against_pydantic():
    assert ARTIFACT_PATH.is_file(), f"Missing contract artifact: {ARTIFACT_PATH}"
    data = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    assert data["contract_version"] == "e01-live-policy-v1"
    examples = data["examples"]

    ActivePolicyResponse.model_validate(examples["active_policy_response"])
    PolicyIntakeSchemaResponse.model_validate(examples["intake_schema_response"])
    PolicyEvaluateRequest.model_validate(examples["evaluate_request"])
    PolicyEvaluateResponse.model_validate(examples["evaluate_response"])
    GrievancePolicyCitizenResponse.model_validate(examples["grievance_policy_citizen_response"])
    GrievancePolicyStaffResponse.model_validate(examples["grievance_policy_staff_response"])
    GrievanceAnswersPatchRequest.model_validate(examples["grievance_answers_patch_request"])
    GrievanceAnswersPatchResponse.model_validate(examples["grievance_answers_patch_response"])
    AdminPolicyValidateResponse.model_validate(examples["admin_validate_failure_response"])
    AdminPolicyPreviewResponse.model_validate(examples["admin_preview_response"])
    AdminPolicyActivateResponse.model_validate(examples["admin_activate_response"])
    AdminPolicyHistoryResponse.model_validate(examples["admin_history_response"])
    GrievancePolicyChangedEvent.model_validate(examples["grievance_policy_changed_event"])
    SlaEvidencePolicyContext.model_validate(examples["raj_sla_evidence_context"])
    DepartmentRoutingContext.model_validate(examples["deven_routing_context"])
