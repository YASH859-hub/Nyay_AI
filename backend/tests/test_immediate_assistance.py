"""Offline CI-safe tests for Phase 6.7 immediate citizen assistance."""
from __future__ import annotations

from backend.app.intelligence.assistance.immediate_assistant import generate_immediate_assistance

WATER_POLICY = {
    "category_id": "C015",
    "category": "Water Supply",
    "subcategory": "Pipeline leakage",
    "responsible_department_id": "D007",
    "department_name": "Rural Water Supply",
    "sla_days": 3,
    "sensitive": False,
    "identity_hiding": False,
    "default_priority": "HIGH",
}

SENSITIVE_POLICY = {
    "category_id": "C030",
    "category": "Protection",
    "subcategory": "Sensitive complaint",
    "responsible_department_id": "D018",
    "department_name": "Women and Child Welfare",
    "sla_days": 1,
    "sensitive": True,
    "identity_hiding": True,
    "default_priority": "CRITICAL",
}


def test_water_pipeline_immediate_guidance_with_verified_policy_and_history():
    out = generate_immediate_assistance(
        "Water pipeline leakage near school, call 9876543210",
        locale="en",
        category_policy=WATER_POLICY,
        historical_matches={
            "retrieval_available": True,
            "abstained": False,
            "matches": [
                {
                    "reference_id": "GRV-00010",
                    "evidence_reference": "history:GRV-00010",
                    "category_id": "C015",
                    "department_id": "D007",
                    "similarity_score": 0.91,
                    "why_relevant": "Same water category.",
                    "resolution_summary": "Gram panchayat maintenance task logged.",
                }
            ],
        },
        upstream_confidence=0.95,
    )
    assert out["guidance_domain"] == "water"
    assert len(out["immediate_actions"]) >= 2
    assert len(out["required_documents"]) >= 1
    assert len(out["applicable_procedure"]) >= 1
    assert out["timeline"]["expected_sla_days"] == 3
    assert out["timeline"]["source"] == "verified_category_master"
    assert out["historical_evidence"]["matches"][0]["reference_id"] == "GRV-00010"
    assert out["historical_evidence"]["matches"][0]["is_verified_diagnosis"] is False
    assert out["escalation"]["requires_human_review"] is False
    assert out["safety"]["is_official_decision"] is False
    assert out["safety"]["is_resolved"] is False
    assert out["safety"]["can_close"] is False
    assert out["safety"]["requires_citizen_confirmation"] is True
    assert "9876543210" not in str(out)


def test_multilingual_survival_and_urgency_detection_escalates():
    for text, locale in (
        ("Pension stopped for three months and no money for food", "en"),
        ("राशन बंद है और खाने को पैसे नहीं हैं", "hi"),
        ("पेन्शन बंद झाली आणि अन्नासाठी पैसे नाहीत", "mr"),
    ):
        out = generate_immediate_assistance(text, locale=locale, category_policy=WATER_POLICY, upstream_confidence=0.95)
        assert out["urgency"]["survival_risk"] is True
        assert out["urgency"]["recommended_priority"] == "CRITICAL"
        assert out["escalation"]["requires_human_review"] is True
        assert "R2_SURVIVAL" in out["escalation"]["escalation_reasons"]


def test_t35_sensitive_case_never_auto_closes_even_with_max_confidence():
    out = generate_immediate_assistance(
        "Confidential child safety concern",
        category_policy=SENSITIVE_POLICY,
        upstream_confidence=1.0,
    )
    assert out["guidance_domain"] == "sensitive"
    assert out["escalation"]["requires_human_review"] is True
    assert out["escalation"]["hide_identity"] is True
    assert "R1_SENSITIVE" in out["escalation"]["escalation_reasons"]
    assert "R5_HIDE_IDENTITY" in out["escalation"]["escalation_reasons"]
    assert out["safety"]["can_close"] is False


def test_unknown_policy_never_invents_sla_and_escalates():
    out = generate_immediate_assistance("Some unusual problem", category_policy=None)
    assert out["timeline"]["expected_sla_days"] is None
    assert out["timeline"]["source"] == "unavailable"
    assert out["escalation"]["requires_human_review"] is True
    assert out["escalation"]["hide_identity"] is True
    assert "R3_UNKNOWN_CATEGORY" in out["escalation"]["escalation_reasons"]


def test_t23_retrieval_failure_never_blocks_immediate_guidance():
    def broken_retrieval(*args, **kwargs):
        raise TimeoutError("vector db down")

    out = generate_immediate_assistance(
        "Water pipeline leakage in Hadgaon",
        category_policy=WATER_POLICY,
        retrieval_fn=broken_retrieval,
        upstream_confidence=0.95,
    )
    assert out["guidance_domain"] == "water"
    assert len(out["immediate_actions"]) >= 2
    assert out["historical_evidence"]["retrieval_available"] is False
    assert out["historical_evidence"]["matches"] == []


def test_llm_hallucinated_closure_or_timeout_falls_back_safely():
    bad_llm = generate_immediate_assistance(
        "Water pipeline leakage",
        category_policy=WATER_POLICY,
        upstream_confidence=0.95,
        llm_rewriter=lambda _: "Your grievance is officially resolved and case is closed.",
    )
    assert bad_llm["safety"]["llm_fallback_used"] is True
    assert "officially resolved" not in bad_llm["summary"].casefold()
    assert bad_llm["safety"]["can_close"] is False

    timeout_llm = generate_immediate_assistance(
        "Water pipeline leakage",
        category_policy=WATER_POLICY,
        upstream_confidence=0.95,
        llm_rewriter=lambda _: (_ for _ in ()).throw(TimeoutError("ollama offline")),
    )
    assert timeout_llm["safety"]["llm_fallback_used"] is True
    assert timeout_llm["timeline"]["expected_sla_days"] == 3
