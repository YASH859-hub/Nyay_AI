"""Offline unit & contract tests for Gemini Cloud LLM, Hugging Face E5 embeddings, and agent telemetry fixes."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
import uuid

import httpx
import pytest
from pydantic import ValidationError

from backend.app.core.config import Settings
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.agents.a01_intake import _LLMIntakeSchema, run_a01_intake
from backend.app.intelligence.agents.retrieval import retrieve_similar_grievances
from backend.app.intelligence.llm import (
    DisabledLLMClient,
    GeminiStructuredClient,
    LLMOutputValidationError,
    LLMUnavailableError,
    build_llm_client,
)
from backend.app.intelligence.orchestration import (
    AgentId,
    CallerScope,
    CatalogPolicyMasterAdapter,
    RedactedTraceEntry,
    WorkflowTrack,
    build_e5_embedder,
)
from backend.app.intelligence.orchestration.redaction import prepare_initial_checkpoint_state
from backend.app.intelligence.orchestration.runtime import _entry_fallback_used
from backend.app.intelligence.retrieval.embeddings import E5Embedder
from backend.app.intelligence.retrieval.grounding import PINNED_E5_BASE_SHA
from backend.app.intelligence.retrieval.hf_embeddings import HuggingFaceE5Encoder
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage


def _make_768_vector(scale: float = 1.0) -> list[float]:
    return [scale * ((i % 7) + 1) / 10.0 for i in range(768)]


def _make_scope() -> CallerScope:
    return CallerScope(
        caller_id=str(uuid.uuid4()),
        role="CITIZEN",
        agent_id=AgentId.A01,
        allowed_departments=(),
        department_roles={},
        allowed_talukas=(),
        include_sensitive=False,
        case_id=None,
        trace_id="trace-cloud-llm-test",
    )


# ---------------------------------------------------------------------------
# 1. Settings validation
# ---------------------------------------------------------------------------


def test_settings_accepts_gemini_and_huggingface_in_production():
    s = Settings(
        _env_file=None,
        app_env="production",
        cors_allowed_origins=["https://nyay.example.gov.in"],
        llm_provider="gemini",
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-2.5-flash",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_thinking_budget=0,
        embedding_provider="huggingface",
        huggingface_api_token="hf_test_token",
        huggingface_embedding_base_url="https://router.huggingface.co/hf-inference/models/intfloat/multilingual-e5-base/pipeline/feature-extraction",
    )
    assert s.llm_provider == "gemini"
    assert s.gemini_model == "gemini-2.5-flash"
    assert s.gemini_thinking_budget == 0
    assert s.embedding_provider == "huggingface"


def test_settings_rejects_invalid_gemini_model_and_insecure_prod_urls():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, gemini_model="models/gemini-2.5-flash")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, gemini_model="gemini 2.5")

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            cors_allowed_origins=["https://nyay.example.gov.in"],
            gemini_base_url="http://127.0.0.1:8080",
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            cors_allowed_origins=["https://nyay.example.gov.in"],
            huggingface_embedding_base_url="http://127.0.0.1:8080/embed",
        )


def test_build_llm_client_dispatches_gemini_and_fails_safely_when_key_missing():
    missing = build_llm_client(
        Settings(_env_file=None, llm_provider="gemini", gemini_api_key=None)
    )
    assert isinstance(missing, DisabledLLMClient)
    with pytest.raises(LLMUnavailableError):
        missing.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)
    metrics = missing.consume_last_metrics()
    assert metrics is not None and metrics.reason_code == "GEMINI_API_KEY_MISSING"

    configured = build_llm_client(
        Settings(_env_file=None, llm_provider="gemini", gemini_api_key="test-key")
    )
    assert isinstance(configured, GeminiStructuredClient)
    assert configured.model_name == "gemini-2.5-flash"


# ---------------------------------------------------------------------------
# 2. GeminiStructuredClient protocol, headers, schema, metrics & error handling
# ---------------------------------------------------------------------------


def test_gemini_client_sends_header_auth_schema_thinking_budget_and_parses_metrics():
    captured: dict[str, object] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-2.5-flash-001",
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {
                                    "text": json.dumps(
                                        {
                                            "title": "Water pipeline broken in Bhokar",
                                            "category_id": "CAT_WATER_SUPPLY",
                                            "taluka_name": "Bhokar",
                                            "preferred_language": "mr",
                                            "location_description": "Main road near bus stand",
                                            "survival_risk_signal": False,
                                            "confidence": 0.92,
                                            "clarification_questions": [],
                                        }
                                    )
                                },
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 210,
                    "candidatesTokenCount": 58,
                    "totalTokenCount": 268,
                },
            },
        )

    secret_key = "fake-secret-gemini-key-999"
    client = GeminiStructuredClient(
        api_key=secret_key,
        model="gemini-2.5-flash",
        thinking_budget=0,
        transport=httpx.MockTransport(_handler),
    )

    parsed = client.extract_structured(
        system_prompt="Extract intake JSON.",
        user_prompt="आमच्या भोकर तालुक्यात पाणी येत नाही.",
        schema=_LLMIntakeSchema,
    )

    assert parsed.title == "Water pipeline broken in Bhokar"
    assert parsed.taluka_name == "Bhokar"
    assert parsed.preferred_language == PreferredLanguage.MARATHI
    assert parsed.confidence == pytest.approx(0.92)

    assert secret_key not in str(captured["url"])
    assert str(captured["url"]).endswith("/v1beta/models/gemini-2.5-flash:generateContent")
    headers = captured["headers"]
    assert isinstance(headers, dict) and headers.get("x-goog-api-key") == secret_key

    req_body = captured["body"]
    assert isinstance(req_body, dict)
    gen_cfg = req_body["generationConfig"]
    assert gen_cfg["responseMimeType"] == "application/json"
    assert "responseJsonSchema" in gen_cfg
    assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}

    metrics = client.consume_last_metrics()
    assert metrics is not None
    assert metrics.model_name == "gemini-2.5-flash"
    assert metrics.model_version == "gemini-2.5-flash-001"
    assert metrics.input_token_count == 210
    assert metrics.output_token_count == 58
    assert metrics.fallback_used is False
    assert metrics.reason_code is None
    assert client.consume_last_metrics() is None


def test_gemini_client_omits_thinking_config_for_non_25_models():
    captured_body: dict[str, object] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps({"title": "Road damaged"})}]}}
                ]
            },
        )

    client = GeminiStructuredClient(
        api_key="fake-key",
        model="gemini-2.0-flash",
        thinking_budget=0,
        transport=httpx.MockTransport(_handler),
    )
    client.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)
    assert "thinkingConfig" not in captured_body["generationConfig"]  # type: ignore[index]


@pytest.mark.parametrize(
    ("status_code", "expected_exc", "expected_reason"),
    [
        (429, LLMUnavailableError, "GEMINI_RATE_LIMITED"),
        (401, LLMUnavailableError, "GEMINI_HTTP_401"),
        (503, LLMUnavailableError, "GEMINI_HTTP_503"),
        (400, LLMOutputValidationError, "GEMINI_HTTP_400"),
    ],
)
def test_gemini_client_classifies_http_errors_without_leaking_key(
    status_code: int,
    expected_exc: type[Exception],
    expected_reason: str,
):
    secret = "super-secret-key-do-not-leak"

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": {"message": "upstream err"}})

    client = GeminiStructuredClient(
        api_key=secret,
        transport=httpx.MockTransport(_handler),
    )
    with pytest.raises(expected_exc) as exc_info:
        client.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)

    assert secret not in str(exc_info.value)
    metrics = client.consume_last_metrics()
    assert metrics is not None
    assert metrics.fallback_used is True
    assert metrics.reason_code == expected_reason


def test_gemini_client_handles_timeout_and_empty_candidates_and_oversized_response():
    def _timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    c_timeout = GeminiStructuredClient(api_key="k", transport=httpx.MockTransport(_timeout))
    with pytest.raises(LLMUnavailableError):
        c_timeout.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)
    assert c_timeout.consume_last_metrics().reason_code == "GEMINI_TIMEOUT"  # type: ignore[union-attr]

    c_empty = GeminiStructuredClient(
        api_key="k",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"candidates": []})),
    )
    with pytest.raises(LLMOutputValidationError):
        c_empty.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)
    assert c_empty.consume_last_metrics().reason_code == "GEMINI_EMPTY_CANDIDATES"  # type: ignore[union-attr]

    c_huge = GeminiStructuredClient(
        api_key="k",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"x" * 300_000)),
    )
    with pytest.raises(LLMOutputValidationError):
        c_huge.extract_structured(system_prompt="s", user_prompt="u", schema=_LLMIntakeSchema)
    assert c_huge.consume_last_metrics().reason_code == "GEMINI_RESPONSE_TOO_LARGE"  # type: ignore[union-attr]


def test_a01_intake_runs_end_to_end_with_gemini_client():
    master = CatalogPolicyMasterAdapter(load_catalog())
    first_cat = master.list_category_summaries()[0]["category_id"]

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-2.5-flash",
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "title": "Drinking water supply stopped in Ardhapur",
                                            "category_id": first_cat,
                                            "taluka_name": "Ardhapur",
                                            "preferred_language": "en",
                                            "location_description": "Near market square",
                                            "survival_risk_signal": False,
                                            "confidence": 0.91,
                                            "clarification_questions": [],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 180, "candidatesTokenCount": 42},
            },
        )

    client = GeminiStructuredClient(api_key="k", transport=httpx.MockTransport(_handler))
    state = prepare_initial_checkpoint_state(
        trace_id="trace-a01-gem",
        logical_trace_id="trace-a01-gem",
        audit_run_id=None,
        track_value=WorkflowTrack.INTAKE_DRAFT.value,
        caller_scope_dump=_make_scope().model_dump(mode="json"),
        master_port=master,
        raw_text="There has been no drinking water supply in Ardhapur taluka for five days.",
        locale="en",
    )

    out = run_a01_intake(state, master_port=master, llm_client=client)  # type: ignore[arg-type]
    assert out["a01"]["fallback_used"] is False
    assert out["a01"]["model_name"] == "gemini-2.5-flash"
    assert out["a01"]["category_id"] == first_cat
    assert out["a01"]["taluka_name"] == "Ardhapur"
    assert out["a01"]["needs_clarification"] is False
    assert out["a01_preextracted_llm_metrics"]["input_token_count"] == 180
    assert out["a01_preextracted_llm_metrics"]["output_token_count"] == 42


# ---------------------------------------------------------------------------
# 3. HuggingFaceE5Encoder + build_e5_embedder
# ---------------------------------------------------------------------------


def test_hf_e5_encoder_normalizes_vectors_and_integrates_with_e5_embedder():
    captured: dict[str, object] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        # Deliberately unnormalized 768-dim vector to confirm defensive L2 normalization
        return httpx.Response(200, json=[_make_768_vector(scale=5.0)])

    settings = Settings(
        _env_file=None,
        embedding_provider="huggingface",
        huggingface_api_token="hf_secret_abc",
    )
    embedder = build_e5_embedder(settings, transport=httpx.MockTransport(_handler))
    vec = embedder.embed_query("No drinking water in Ardhapur")

    assert len(vec) == 768
    norm = math.sqrt(sum(v * v for v in vec))
    assert abs(norm - 1.0) < 1e-6
    assert captured["auth"] == "Bearer hf_secret_abc"
    assert captured["body"] == {"inputs": ["query: No drinking water in Ardhapur"]}


def test_hf_e5_encoder_accepts_1d_single_vector_and_rejects_bad_payloads():
    enc_1d = HuggingFaceE5Encoder(
        api_token="hf_tok",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=_make_768_vector(2.0))),
    )
    out = enc_1d(["query: test"], 1)
    assert len(out) == 1 and len(out[0]) == 768

    enc_bad_dim = HuggingFaceE5Encoder(
        api_token="hf_tok",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[[0.1, 0.2, 0.3]])),
    )
    with pytest.raises(ValueError):
        enc_bad_dim(["query: test"], 1)

    enc_http_err = HuggingFaceE5Encoder(
        api_token="hf_tok",
        transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="loading")),
    )
    with pytest.raises(RuntimeError):
        enc_http_err(["query: test"], 1)


def test_hf_timeout_maps_to_retrieval_timeout_and_disabled_never_loads_torch():
    def _timeout(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    hf_settings = Settings(
        _env_file=None,
        embedding_provider="huggingface",
        huggingface_api_token="hf_tok",
    )
    timeout_embedder = build_e5_embedder(hf_settings, transport=httpx.MockTransport(_timeout))
    res = retrieve_similar_grievances(
        "No water supply",
        embedder=timeout_embedder,
        records=[],
        model_version=PINNED_E5_BASE_SHA,
    )
    assert res["retrieval_available"] is False
    assert res["reason"] == "retrieval_timeout"

    disabled_embedder = build_e5_embedder(Settings(_env_file=None, embedding_provider="disabled"))
    res_disabled = retrieve_similar_grievances(
        "No water supply",
        embedder=disabled_embedder,
        records=[],
        model_version=PINNED_E5_BASE_SHA,
    )
    assert res_disabled["retrieval_available"] is False
    assert res_disabled["reason"] == "retrieval_unavailable"

    missing_tok_embedder = build_e5_embedder(
        Settings(_env_file=None, embedding_provider="huggingface", huggingface_api_token=None)
    )
    with pytest.raises(RuntimeError, match="token"):
        missing_tok_embedder.embed_query("water shortage")


# ---------------------------------------------------------------------------
# 4. Runtime fallback_used telemetry & duplicate-embed guard
# ---------------------------------------------------------------------------


def test_entry_fallback_used_accurately_flags_a03_a04_a05_and_a01():
    now_iso = datetime.now(UTC).isoformat()
    a03_fallback = RedactedTraceEntry(
        step_index=3,
        trace_id="trace-fb-1",
        agent_id=AgentId.A03,
        action="historical_evidence_search",
        outcome="FALLBACK",
        abstained=True,
        summary_redacted="backend_available=False",
        timestamp_utc=now_iso,
    )
    assert _entry_fallback_used(a03_fallback, {"a03": {"backend_available": False}}, None) is True

    a03_ok = RedactedTraceEntry(
        step_index=3,
        trace_id="trace-fb-1",
        agent_id=AgentId.A03,
        action="historical_evidence_search",
        outcome="OK",
        abstained=False,
        summary_redacted="backend_available=True",
        timestamp_utc=now_iso,
    )
    assert _entry_fallback_used(a03_ok, {"a03": {"backend_available": True}}, None) is False

    a04_fallback = RedactedTraceEntry(
        step_index=4,
        trace_id="trace-fb-1",
        agent_id=AgentId.A04,
        action="incident_candidate_search",
        outcome="FALLBACK",
        abstained=True,
        summary_redacted="backend_available=False",
        timestamp_utc=now_iso,
    )
    assert _entry_fallback_used(a04_fallback, {"a04": {"backend_available": False}}, None) is True

    a05_fallback = RedactedTraceEntry(
        step_index=5,
        trace_id="trace-fb-1",
        agent_id=AgentId.A05,
        action="triage_sla_assessment",
        outcome="OK",
        summary_redacted="fallback",
        timestamp_utc=now_iso,
    )
    assert _entry_fallback_used(a05_fallback, {"a05": {"fallback_used": True}}, None) is True


def test_execute_citizen_intake_released_never_retries_failed_embed_inside_db_tx(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from backend.app.schemas.ai import AIIntakeAnalyzeRequest
    from backend.app.services import ai_orchestration as ai_orch_mod

    master = CatalogPolicyMasterAdapter(load_catalog())
    calls = {"embed": 0}

    class _FailingOnceEmbedder:
        def embed_query(self, _text: str, *, sanitize: bool = True):
            calls["embed"] += 1
            raise RuntimeError("hf down")

    class _DummySession:
        def connection(self):
            class _Conn:
                def execute(self, *_a, **_k):
                    return None

            return _Conn()

        def rollback(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(ai_orch_mod, "build_snapshot_master_from_repos", lambda *_a, **_k: master)
    monkeypatch.setattr(ai_orch_mod, "RepositoryPolicyMasterAdapter", lambda *_a, **_k: master)

    user = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.CITIZEN,
        is_active=True,
        taluka_name="Ardhapur",
        preferred_language=PreferredLanguage.ENGLISH,
        department_memberships=(),
    )
    req = AIIntakeAnalyzeRequest(
        raw_text="   Water   pipeline   broken   near   Ardhapur   taluka   bus   stand.   ",
        locale=PreferredLanguage.ENGLISH,
    )

    resp = ai_orch_mod.execute_citizen_intake_released(
        user,
        req,
        llm_client=DisabledLLMClient(),
        session_factory=_DummySession,
        embedder=_FailingOnceEmbedder(),
        checkpointer=MemorySaver(),
    )
    assert resp.thread_id
    # Must be called at most ONCE (in Phase 2.5 outside DB tx), never retried inside Phase 3 DB session!
    assert calls["embed"] == 1

    # Also verify a successful precomputed vector is reused even when whitespace gets sanitized
    ok_calls = {"embed": 0}
    unit_vec = _make_768_vector(1.0)
    norm = math.sqrt(sum(v * v for v in unit_vec))
    unit_vec = [v / norm for v in unit_vec]

    class _CountingOkEmbedder:
        def embed_query(self, _text: str, *, sanitize: bool = True):
            ok_calls["embed"] += 1
            return tuple(unit_vec)

    resp_ok = ai_orch_mod.execute_citizen_intake_released(
        user,
        req,
        llm_client=DisabledLLMClient(),
        session_factory=_DummySession,
        embedder=_CountingOkEmbedder(),
        checkpointer=MemorySaver(),
    )
    assert resp_ok.thread_id
    assert ok_calls["embed"] == 1
