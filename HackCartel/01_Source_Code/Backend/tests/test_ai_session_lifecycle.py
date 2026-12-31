from __future__ import annotations

import io
import struct
from typing import Any
import uuid
import wave

from fastapi.testclient import TestClient
import httpx
from langgraph.checkpoint.memory import MemorySaver
import pytest

from backend.app.api.auth_dependencies import (
    get_current_user,
    require_citizen_released,
)
from backend.app.api.dependencies import get_reference_db
from backend.app.api.v1.ai import (
    get_ai_orchestration_service,
    get_citizen_intake_runner,
    get_speech_httpx_client,
)
from backend.app.core.exceptions import AuthorizationError
from backend.app.database.catalog import load_catalog
from backend.app.intelligence.llm import (
    DisabledLLMClient,
    LLMOutputValidationError,
    LLMUnavailableError,
)
from backend.app.intelligence.orchestration import CatalogPolicyMasterAdapter
from backend.app.main import app
from backend.app.schemas.ai import AIIntakeAnalyzeRequest
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.services.ai_orchestration import (
    AIOrchestrationService,
    execute_citizen_intake_released,
)


def _master() -> CatalogPolicyMasterAdapter:
    return CatalogPolicyMasterAdapter(load_catalog())


def _routine_cat():
    catalog = load_catalog()
    return next(
        c
        for c in catalog.categories.values()
        if not c.sensitive and not c.identity_hiding and c.auto_resolution_allowed
    )


def _citizen_user() -> AuthenticatedUserContext:
    return AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="Hadgaon",
        display_name="Lifecycle Citizen",
        is_active=True,
        department_memberships=(),
    )


def _wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(struct.pack("<" + "h" * 160, *([0] * 160)))
    return buf.getvalue()


class _TrackedSession:
    def __init__(self, tracker: dict[str, Any]) -> None:
        self._tracker = tracker
        self.closed = False
        tracker["open_count"] += 1
        tracker["total_created"] += 1

    def connection(self) -> "_TrackedSession":
        return self

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        class _R:
            def all(self):
                return []

            def scalar_one_or_none(self):
                return None

        return _R()

    def scalars(self, *args: Any, **kwargs: Any) -> Any:
        class _S:
            def all(self):
                return []

        return _S()

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._tracker["open_count"] -= 1


def test_execute_citizen_intake_released_closes_db_before_llm_and_embedding(
    monkeypatch: Any,
) -> None:
    routine = _routine_cat()
    tracker = {"open_count": 0, "total_created": 0, "snapshots": []}

    monkeypatch.setattr(
        "backend.app.services.ai_orchestration.build_snapshot_master_from_repos",
        lambda *args, **kwargs: _master(),
    )
    monkeypatch.setattr(
        "backend.app.services.ai_orchestration.RepositoryPolicyMasterAdapter",
        lambda *args, **kwargs: _master(),
    )

    class _SpyLLM:
        model_name = "test-spy-llm"

        def __init__(self, mode: str = "ok") -> None:
            self._mode = mode

        def extract_structured(self, *, system_prompt: str, user_prompt: str, schema: type[Any]) -> Any:
            tracker["snapshots"].append(("llm", tracker["open_count"]))
            if self._mode == "timeout":
                raise LLMUnavailableError("Ollama timed out")
            if self._mode == "invalid":
                raise LLMOutputValidationError("Bad JSON")
            if self._mode == "boom":
                raise RuntimeError("Unexpected crash")
            return schema.model_validate(
                {
                    "title": "Water leak in Hadgaon",
                    "category_id": routine.category_id,
                    "taluka_name": "Hadgaon",
                    "preferred_language": "en",
                    "survival_risk_signal": False,
                    "confidence": 0.9,
                    "clarification_questions": [],
                }
            )

    class _SpyEmbedder:
        def embed_query(self, text_value: str, *, sanitize: bool = True) -> list[float]:
            tracker["snapshots"].append(("embedder", tracker["open_count"]))
            return [0.05] * 768

    for mode in ("ok", "timeout", "invalid"):
        tracker["snapshots"].clear()
        res = execute_citizen_intake_released(
            _citizen_user(),
            AIIntakeAnalyzeRequest(
                raw_text="Water leakage in Hadgaon Ward 2.",
                title="Water leak in Hadgaon Ward 2",
                locale=PreferredLanguage.ENGLISH,
                category_id_hint=routine.category_id,
                taluka_hint="Hadgaon",
            ),
            llm_client=_SpyLLM(mode),
            session_factory=lambda: _TrackedSession(tracker),  # type: ignore[return-value]
            embedder=_SpyEmbedder(),
            checkpointer=MemorySaver(),
        )
        assert res.status == "AWAITING_CONFIRMATION"
        assert tracker["open_count"] == 0
        for stage, open_at_stage in tracker["snapshots"]:
            assert open_at_stage == 0, f"DB session remained open during {stage}"

    # Unexpected exception inside LLM cleanly propagates while leaving 0 open sessions
    with pytest.raises(RuntimeError):
        execute_citizen_intake_released(
            _citizen_user(),
            AIIntakeAnalyzeRequest(raw_text="Broken drain in Hadgaon."),
            llm_client=_SpyLLM("boom"),
            session_factory=lambda: _TrackedSession(tracker),  # type: ignore[return-value]
            embedder=_SpyEmbedder(),
            checkpointer=MemorySaver(),
        )
    assert tracker["open_count"] == 0


def test_require_citizen_released_closes_auth_session_before_speech_and_intake_endpoints(
    monkeypatch: Any,
) -> None:
    routine = _routine_cat()
    citizen = _citizen_user()
    tracker = {"open_count": 0, "total_created": 0, "open_during_route": []}

    def _auth_session_dep():
        s = _TrackedSession(tracker)
        try:
            yield s
        finally:
            s.close()

    def _fake_runner(user: AuthenticatedUserContext, req: AIIntakeAnalyzeRequest):
        tracker["open_during_route"].append(("intake_runner", tracker["open_count"]))
        svc = AIOrchestrationService(
            master_port=_master(),
            llm_client=DisabledLLMClient(),
            checkpointer=MemorySaver(),
        )
        return svc.analyze_citizen_intake(user, req)

    def _fake_prepare_input(**kwargs: Any) -> dict[str, Any]:
        tracker["open_during_route"].append(("sarvam_prepare", tracker["open_count"]))
        return {
            "source": "voice",
            "complaint_text": "Pump failure in Hadgaon.",
            "language": "en-IN",
            "needs_review": True,
            "fallback": None,
            "language_fallback_used": False,
            "uncertainty": None,
            "editable": True,
        }

    monkeypatch.setattr("backend.app.api.v1.ai.prepare_input", _fake_prepare_input)

    class _FakeHttpx:
        def post(self, *args: Any, **kwargs: Any) -> Any:
            raise httpx.TimeoutException("unused")

    app.dependency_overrides[get_reference_db] = _auth_session_dep
    app.dependency_overrides[get_current_user] = lambda: citizen
    app.dependency_overrides[get_citizen_intake_runner] = lambda: _fake_runner
    app.dependency_overrides[get_speech_httpx_client] = lambda: _FakeHttpx()

    try:
        client = TestClient(app)

        # 1. /intake/analyze
        r1 = client.post(
            "/api/v1/ai/intake/analyze",
            json={
                "raw_text": "Pump failure in Hadgaon Ward 1.",
                "category_id_hint": routine.category_id,
                "taluka_hint": "Hadgaon",
            },
        )
        assert r1.status_code == 200
        assert ("intake_runner", 0) in tracker["open_during_route"]
        assert tracker["open_count"] == 0

        # 2. /speech/transcribe (with short-lived auth session closed before Sarvam prepare_input)
        r2 = client.post(
            "/api/v1/ai/speech/transcribe",
            data={"locale": "en-IN", "consent": "true"},
            files={"file": ("clip.wav", _wav_bytes(), "audio/wav")},
        )
        assert r2.status_code == 200
        assert r2.json()["needs_review"] is True
        assert ("sarvam_prepare", 0) in tracker["open_during_route"]
        assert tracker["open_count"] == 0

        # 3. Authorization failure returns 403 and closes session
        def _deny():
            raise AuthorizationError("Staff denied on citizen route")

        app.dependency_overrides[require_citizen_released] = _deny
        r3 = client.post(
            "/api/v1/ai/intake/analyze",
            json={"raw_text": "Pump failure in Hadgaon."},
        )
        assert r3.status_code == 403
        assert tracker["open_count"] == 0
    finally:
        app.dependency_overrides.clear()
