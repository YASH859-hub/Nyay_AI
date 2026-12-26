"""Offline regression tests for Phase 6 agent exports, import ordering, and compatibility."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm import LLMUnavailableError, OllamaQwenClient
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    NyaySaathiOrchestrator,
    WorkflowTrack,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_fresh_import_sequence(statement: str) -> None:
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    env["RUN_DB_INTEGRATION_TESTS"] = "false"
    proc = subprocess.run(
        [sys.executable, "-c", statement],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess import failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"


def test_agent_package_exports_graph_nodes_and_deven_agents():
    from backend.app.api.v1 import ai as ai_router_module
    from backend.app.intelligence import agents
    from backend.app.intelligence.agents import (
        EmptyIncidentSearchAdapter,
        EmptyRetrievalSearchAdapter,
        match_incident_candidates,
        retrieve_similar_grievances,
        run_a01_intake,
        run_a02_policy,
        run_a03_evidence,
        run_a04_incidents,
        run_a05_triage_sla,
        run_a06_resolution,
    )
    from backend.app.intelligence.agents.incident import (
        match_incident_candidates as direct_match_incident_candidates,
    )
    from backend.app.intelligence.agents.retrieval import (
        retrieve_similar_grievances as direct_retrieve_similar_grievances,
    )
    from backend.app.intelligence.graphs import build_nyay_saathi_graph
    from backend.app.intelligence.orchestration import (
        NyaySaathiOrchestrator as OrchRuntime,
        OrchestrationRunResult,
    )
    from backend.app.main import app

    for sym in (
        run_a01_intake,
        run_a02_policy,
        run_a03_evidence,
        run_a04_incidents,
        run_a05_triage_sla,
        run_a06_resolution,
        retrieve_similar_grievances,
        match_incident_candidates,
        build_nyay_saathi_graph,
    ):
        assert callable(sym)

    assert "run_a01_intake" in agents.__all__
    assert "retrieve_similar_grievances" in agents.__all__
    assert "match_incident_candidates" in agents.__all__
    assert retrieve_similar_grievances is direct_retrieve_similar_grievances
    assert match_incident_candidates is direct_match_incident_candidates
    assert run_a03_evidence is not retrieve_similar_grievances
    assert run_a04_incidents is not match_incident_candidates
    assert EmptyRetrievalSearchAdapter is not None
    assert EmptyIncidentSearchAdapter is not None
    assert OrchRuntime is NyaySaathiOrchestrator
    assert OrchestrationRunResult is not None
    assert ai_router_module.router is not None

    # Importing FastAPI / agents must not eagerly load heavyweight ML libraries
    assert "sentence_transformers" not in sys.modules
    assert "torch" not in sys.modules

    schema = app.openapi()
    paths = schema.get("paths") or {}
    for expected_path in (
        "/api/v1/ai/speech/transcribe",
        "/api/v1/ai/intake/analyze",
        "/api/v1/ai/intake/{thread_id}/confirm",
        "/api/v1/ai/copilot/analyze",
    ):
        assert expected_path in paths


@pytest.mark.parametrize(
    ("label", "statement"),
    [
        (
            "FastAPI -> Orchestration -> Graph -> Agents",
            (
                "from backend.app.main import app; "
                "from backend.app.intelligence.orchestration import NyaySaathiOrchestrator, OrchestrationRunResult; "
                "from backend.app.intelligence.graphs.nyay_graph import build_nyay_saathi_graph; "
                "from backend.app.intelligence.agents import run_a01_intake, run_a06_resolution; "
                "assert app and callable(run_a01_intake) and callable(run_a06_resolution)"
            ),
        ),
        (
            "Agents -> Graph -> Orchestration -> FastAPI",
            (
                "from backend.app.intelligence.agents import run_a01_intake, retrieve_similar_grievances, match_incident_candidates; "
                "from backend.app.intelligence.graphs.nyay_graph import build_nyay_saathi_graph; "
                "from backend.app.intelligence.orchestration import NyaySaathiOrchestrator; "
                "from backend.app.main import app; "
                "assert app and callable(run_a01_intake)"
            ),
        ),
        (
            "Agent 03 -> Agent 04 -> FastAPI",
            (
                "from backend.app.intelligence.agents.retrieval import retrieve_similar_grievances; "
                "from backend.app.intelligence.agents.incident import match_incident_candidates; "
                "from backend.app.main import app; "
                "assert app and callable(retrieve_similar_grievances) and callable(match_incident_candidates)"
            ),
        ),
        (
            "Graph -> Agents -> Orchestration",
            (
                "from backend.app.intelligence.graphs.nyay_graph import build_nyay_saathi_graph; "
                "from backend.app.intelligence.agents import run_a01_intake, run_a02_policy, run_a03_evidence, run_a04_incidents, run_a05_triage_sla, run_a06_resolution; "
                "from backend.app.intelligence.orchestration import NyaySaathiOrchestrator, OrchestrationRunResult; "
                "assert callable(build_nyay_saathi_graph)"
            ),
        ),
    ],
)
def test_fresh_subprocess_import_order_has_no_circular_dependencies(label: str, statement: str):
    _run_fresh_import_sequence(statement)


def test_multilingual_timeout_and_missing_backends_orchestration_compatibility():
    catalog = load_catalog()
    master = CatalogPolicyMasterAdapter(catalog)
    sensitive = next(c for c in catalog.categories.values() if c.sensitive)

    def _timeout_transport(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Simulated Ollama timeout")

    timeout_client = OllamaQwenClient(
        base_url="http://127.0.0.1:11434",
        model="qwen3:8b",
        timeout_seconds=1.0,
        transport=httpx.MockTransport(_timeout_transport),
    )

    from pydantic import BaseModel

    class _TimeoutSchema(BaseModel):
        title: str | None = None

    with pytest.raises(LLMUnavailableError):
        timeout_client.extract_structured(
            system_prompt="s",
            user_prompt="u",
            schema=_TimeoutSchema,
        )

    orchestrator = NyaySaathiOrchestrator(
        master_port=master,
        llm_client=timeout_client,
        retrieval_port=None,
        incident_port=None,
    )

    # Hindi urgent/sensitive grievance with LLM timeout + unconfigured retrieval/incident backends
    hi_res = orchestrator.start_workflow(
        track=WorkflowTrack.FULL_LIFECYCLE,
        caller_scope=CallerScope(
            caller_id="cit-hi-01",
            role="CITIZEN",
            agent_id=AgentId.A01,
            trace_id="trace-hi-timeout",
        ),
        raw_text="गांव में पेयजल और सुरक्षा की गंभीर समस्या है।",
        locale="hi",
        category_id_hint=sensitive.category_id,
        taluka_hint="Hadgaon",
        survival_risk_hint=True,
        requires_confirmation=False,
    )

    assert hi_res.status == "COMPLETED"
    assert hi_res.human_review_required is True
    assert hi_res.a01 is not None
    assert hi_res.a01.preferred_language.value == "hi"
    assert hi_res.a01.fallback_used is True
    assert "शीर्षक" in " ".join(hi_res.a01.clarification_questions)
    assert hi_res.a02 is not None
    assert "R1_SENSITIVE" in hi_res.a02.rules
    assert "R2_SURVIVAL" in hi_res.a02.rules
    assert hi_res.a02.priority == "CRITICAL"
    assert hi_res.a02.can_close is False
    assert hi_res.a03 is not None
    assert hi_res.a03.abstained is True
    assert hi_res.a03.reason == "retrieval_port_unconfigured"
    assert hi_res.a04 is not None
    assert hi_res.a04.review_recommendation == "NONE"
    assert hi_res.a04.auto_merged is False
    assert hi_res.a06 is not None
    assert hi_res.a06.can_close is False
    assert hi_res.a06.proposal_status == "BLOCKED_SENSITIVE_AUTO_CLOSE"
