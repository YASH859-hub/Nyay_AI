from __future__ import annotations

import json
import uuid

from langgraph.checkpoint.memory import MemorySaver

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm import DisabledLLMClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
    redact_text,
)
from backend.app.intelligence.orchestration.redaction import (
    prepare_initial_checkpoint_state,
    prepare_resume_clarifications,
    sanitize_trace_metadata,
)

SECRET_AND_PII_CANARIES = (
    "citizen.secret@example.org",
    "9876543210",
    "1234 5678 9012",
    "ABCDE1234F",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sigCanary99",
    "Bearer tokCanarySecretValue123456",
    "postgresql://dbuser:SuperPassCanary@localhost:5432/nyay",
    "sk-canaryApiKeySecret123456",
    "password=CanaryPassword9876",
)


def _master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _routine_category_id() -> str:
    catalog = load_catalog()
    return next(
        c.category_id
        for c in catalog.categories.values()
        if not c.sensitive and not c.identity_hiding
    )


_CITIZEN_ID = str(uuid.uuid4())


def _citizen_scope() -> CallerScope:
    return CallerScope(
        caller_id=_CITIZEN_ID,
        role="CITIZEN",
        agent_id=AgentId.A01,
        allowed_departments=(),
        department_roles={},
        allowed_talukas=(),
        include_sensitive=False,
        trace_id="trace-redaction-01",
    )


def _dump_memory_saver_text(saver: MemorySaver) -> str:
    blobs = {
        "storage": repr(saver.storage),
        "writes": repr(saver.writes),
        "blobs": repr(saver.blobs),
    }
    return json.dumps(blobs, ensure_ascii=False)


def test_memory_saver_never_persists_pii_or_secrets_across_initial_and_resume_writes() -> None:
    master = _master()
    saver = MemorySaver()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        checkpointer=saver,
    )
    cat_id = _routine_category_id()
    thread_id = f"redact-{uuid.uuid4()}"

    poisoned_text = (
        "हदगाव येथे पिण्याचे पाणी बंद आहे. कृपया तक्रार पहा: "
        "citizen.secret@example.org 9876543210 Aadhaar 1234 5678 9012 PAN ABCDE1234F "
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sigCanary99 "
        "Bearer tokCanarySecretValue123456 "
        "postgresql://dbuser:SuperPassCanary@localhost:5432/nyay "
        "sk-canaryApiKeySecret123456 password=CanaryPassword9876"
    )
    poisoned_hint_cat = f"CAT-INVALID-sk-canaryApiKeySecret123456"
    poisoned_hint_taluka = "InvalidTaluka citizen.secret@example.org 9876543210"

    res = orchestrator.start_workflow(
        thread_id=thread_id,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text=poisoned_text,
        locale="mr",
        title="पाणी पुरवठा तक्रार citizen.secret@example.org 9876543210",
        category_id_hint=poisoned_hint_cat,
        taluka_hint=poisoned_hint_taluka,
        location_description="Ward 2 Bearer tokCanarySecretValue123456 ABCDE1234F",
    )
    assert res.status == "CLARIFICATION_REQUIRED"

    # Resume with poisoned clarifications containing PII and credentials in every text field.
    res2 = orchestrator.resume_confirmation(
        thread_id=thread_id,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={
            "title": "दुरुस्ती विनंती sk-canaryApiKeySecret123456",
            "description": (
                "नांदेड मध्ये नळ बंद आहे. संपर्क 9876543210 "
                "postgresql://dbuser:SuperPassCanary@localhost:5432/nyay "
                "password=CanaryPassword9876"
            ),
            "category_id": cat_id,
            "taluka_name": "InvalidTalukaFromResume 1234 5678 9012",
            "location_description": "Near school ABCDE1234F eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sigCanary99",
        },
    )
    assert res2.status == "CLARIFICATION_REQUIRED"

    # Resume again with valid taluka and confirm
    res3 = orchestrator.resume_confirmation(
        thread_id=thread_id,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"taluka_name": "नांदेड"},
    )
    assert res3.status in {"AWAITING_CONFIRMATION", "COMPLETED"}

    raw_store = _dump_memory_saver_text(saver)
    for canary in SECRET_AND_PII_CANARIES:
        assert canary not in raw_store, f"Secret/PII canary {canary!r} persisted in checkpoint storage"

    # Marathi Unicode survives redaction
    assert "पाणी" in raw_store or "नांदेड" in raw_store or "Nanded" in raw_store


def test_prepare_initial_checkpoint_state_and_resume_canonicalize_and_reject_invalid_hints() -> None:
    master = _master()
    cat_id = _routine_category_id()

    state = prepare_initial_checkpoint_state(
        trace_id="trace-prep",
        track_value=WorkflowTrack.INTAKE_DRAFT.value,
        caller_scope_dump=_citizen_scope().model_dump(mode="json"),
        master_port=master,
        raw_text="Water issue in Nanded. Contact 9876543210",
        locale="mr-IN",
        category_id_hint="BOGUS_CAT_999",
        taluka_hint="InvalidCitySecret",
        proposed_resolution_summary="Resolved by officer Bearer tokCanarySecretValue123456",
    )
    assert state["locale"] == "mr"
    assert state["category_id_hint"] is None
    assert state["category_hint_invalid"] is True
    assert state["taluka_hint"] is None
    assert state["taluka_hint_invalid"] is True
    assert "9876543210" not in state["raw_text"]
    assert "tokCanarySecretValue123456" not in str(state["proposed_resolution_summary"])

    clar = prepare_resume_clarifications(
        {
            "category_id": cat_id,
            "taluka_name": "हदगांव",
            "locale": "hi-IN",
            "location_description": "Near depot citizen.secret@example.org",
        },
        master_port=master,
    )
    assert clar is not None
    assert clar["category_id"] == cat_id
    assert clar["category_hint_invalid"] is False
    assert clar["taluka_name"] == "Hadgaon"
    assert clar["taluka_hint_invalid"] is False
    assert clar["locale"] == "hi"
    assert "citizen.secret@example.org" not in clar["location_description"]


def test_invalid_explicit_override_never_restores_prior_valid_slot() -> None:
    master = _master()
    cat_id = _routine_category_id()
    saver = MemorySaver()
    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=DisabledLLMClient(),
        checkpointer=saver,
    )
    tid = f"slot-clear-{uuid.uuid4()}"

    r1 = orchestrator.start_workflow(
        thread_id=tid,
        track=WorkflowTrack.INTAKE_DRAFT,
        caller_scope=_citizen_scope(),
        raw_text="Broken tap in Hadgaon needs fixing.",
        locale="en",
        title="Broken tap in Hadgaon",
        category_id_hint=cat_id,
        taluka_hint="Hadgaon",
    )
    assert r1.status == "AWAITING_CONFIRMATION"
    assert r1.a01 is not None and r1.a01.taluka_name == "Hadgaon"

    # Explicit invalid taluka must invalidate/clear the slot rather than falling back to prior Hadgaon
    r2 = orchestrator.resume_confirmation(
        thread_id=tid,
        caller_id=_CITIZEN_ID,
        confirmed=True,
        clarifications={"taluka_name": "NonExistentTalukaXYZ"},
    )
    assert r2.status == "CLARIFICATION_REQUIRED"
    assert r2.a01 is not None
    assert r2.a01.taluka_name is None
    assert "taluka_name" in r2.a01.missing_fields


def test_trace_and_error_redaction_strips_credentials() -> None:
    meta = sanitize_trace_metadata(
        {
            "raw_text": "Should be dropped",
            "password": "CanaryPassword9876",
            "note": "Failed connecting to postgresql://dbuser:SuperPassCanary@localhost:5432/nyay",
        }
    )
    assert "raw_text" not in meta
    assert "password" not in meta
    assert "SuperPassCanary" not in str(meta["note"])
    assert "[REDACTED_SECRET]" in str(meta["note"])
    assert "[REDACTED_ID]" in redact_text("PAN ABCDE1234F")
