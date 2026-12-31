"""Tests for playback-only officer resolution translation and privacy guards."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest

import backend.app.api.v1.ai as ai_api_mod
from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db
from backend.app.core.config import Settings
from backend.app.intelligence.llm.base import LLMUnavailableError
from backend.app.intelligence.speech.resolution_translation import (
    detect_summary_language,
    translate_resolution_for_playback,
)
from backend.app.main import app
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage


class _StubTranslatorLLM:
    def __init__(self, output_text: str) -> None:
        self.model_name = "qwen3:8b"
        self._output_text = output_text
        self.calls: list[str] = []

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema):
        self.calls.append(user_prompt)
        return schema.model_validate({"translated_text": self._output_text})


def test_same_language_summary_skips_llm_and_preserves_original():
    llm = _StubTranslatorLLM("unused")
    summary = "पाण्याची पाइपलाइन दुरुस्त केली आहे आणि पाणीपुरवठा सुरू केला आहे."
    result = translate_resolution_for_playback(
        summary=summary,
        target_language="mr",
        is_sensitive=False,
        llm_provider="ollama",
        llm_client=llm,
    )
    assert result.translated is False
    assert result.translation_available is True
    assert result.playback_language == "mr"
    assert result.playback_text == summary
    assert result.original_text_preserved is True
    assert llm.calls == []


@pytest.mark.parametrize(
    "target,translated",
    [
        ("mr", "मुख्य पाण्याची पाइपलाइन दुरुस्त केली आहे आणि पाणीपुरवठा पूर्ववत केला आहे."),
        ("hi", "मुख्य पानी की पाइपलाइन की मरम्मत कर दी गई है और आपूर्ति बहाल कर दी गई है।"),
    ],
)
def test_english_resolution_translated_for_playback_via_local_ollama(target, translated):
    llm = _StubTranslatorLLM(translated)
    original = "Replaced the burst water pipeline section and restored supply. Call 9876543210."
    result = translate_resolution_for_playback(
        summary=original,
        target_language=target,
        is_sensitive=False,
        llm_provider="ollama",
        llm_client=llm,
    )
    assert result.translated is True
    assert result.translation_available is True
    assert result.playback_language == target
    assert result.playback_text == translated
    assert result.translation_provider == "ollama"
    assert result.original_text_preserved is True
    # PII must be redacted before reaching the LLM
    assert len(llm.calls) == 1
    assert "9876543210" not in llm.calls[0]


def test_external_paid_provider_gemini_and_disabled_never_called():
    llm = _StubTranslatorLLM("पाण्याची पाइपलाइन दुरुस्त केली आहे.")
    original = "Replaced the burst water pipeline section and restored supply."
    for provider in ("gemini", "disabled"):
        result = translate_resolution_for_playback(
            summary=original,
            target_language="mr",
            is_sensitive=False,
            llm_provider=provider,
            llm_client=llm,
        )
        assert result.translated is False
        assert result.translation_available is False
        assert result.playback_language == "en"
        assert result.playback_text == original
        assert result.fallback_reason == "local_translation_provider_unavailable"
        assert result.original_text_preserved is True
    assert llm.calls == []


def test_sensitive_grievance_never_sent_to_translator():
    llm = _StubTranslatorLLM("पाण्याची पाइपलाइन दुरुस्त केली आहे.")
    original = "Confidential resolution completed by designated protection officer."
    result = translate_resolution_for_playback(
        summary=original,
        target_language="mr",
        is_sensitive=True,
        llm_provider="ollama",
        llm_client=llm,
    )
    assert result.translated is False
    assert result.translation_available is False
    assert result.playback_language == "en"
    assert result.playback_text == original
    assert result.fallback_reason == "sensitive_grievance_excluded"
    assert llm.calls == []


def test_untranslated_english_output_rejected_as_invalid_script():
    llm = _StubTranslatorLLM("Still returned English text without translating.")
    original = "Replaced the burst water pipeline section and restored supply."
    result = translate_resolution_for_playback(
        summary=original,
        target_language="hi",
        is_sensitive=False,
        llm_provider="ollama",
        llm_client=llm,
    )
    assert result.translated is False
    assert result.translation_available is False
    assert result.playback_language == "en"
    assert result.playback_text == original
    assert result.fallback_reason == "translation_failed_or_invalid_script"


def test_unavailable_local_llm_fails_closed():
    class _FailingLLM:
        model_name = "qwen3:8b"

        def extract_structured(self, **_kwargs):
            raise LLMUnavailableError("ollama unreachable")

    original = "Replaced the burst water pipeline section and restored supply."
    result = translate_resolution_for_playback(
        summary=original,
        target_language="mr",
        is_sensitive=False,
        llm_provider="ollama",
        llm_client=_FailingLLM(),
    )
    assert result.translated is False
    assert result.translation_available is False
    assert result.playback_language == "en"
    assert result.playback_text == original
    assert result.fallback_reason == "translation_unavailable"


def test_detect_summary_language_distinguishes_mr_hi_and_en():
    assert detect_summary_language("पाण्याची पाइपलाइन फुटली आहे.", "en") == "mr"
    assert detect_summary_language("मुख्य सड़क की मरम्मत पूरी हुई।", "en") == "hi"
    assert detect_summary_language("Pipeline repair completed today.", "mr") == "en"


def test_resolution_speech_text_endpoint_auth_and_preserves_stored_summary(monkeypatch):
    citizen_id = uuid.UUID("70000000-0000-4000-8000-000000000001")
    other_citizen_id = uuid.UUID("70000000-0000-4000-8000-000000000002")
    grievance_id = uuid.UUID("70000000-0000-4000-8000-000000000010")
    resolution_id = uuid.UUID("70000000-0000-4000-8000-000000000020")
    stored_summary = "Replaced the burst water pipeline section and restored supply."

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    fake_session = _FakeSession()
    fake_grievance = SimpleNamespace(
        id=grievance_id,
        original_language="mr",
        is_sensitive=False,
        identity_hiding=False,
    )
    fake_resolution = SimpleNamespace(
        id=resolution_id,
        grievance_id=grievance_id,
        public_resolution_summary=stored_summary,
        resolved_at=datetime.now(timezone.utc),
    )

    class _FakeGrievanceRepo:
        def __init__(self, _s):
            pass

        def get_for_citizen_by_id(self, cid, gid):
            if cid == citizen_id and gid == grievance_id:
                return fake_grievance
            return None

    class _FakeFeedbackRepo:
        def __init__(self, _s):
            pass

        def get_latest_resolution_projection(self, gid):
            return fake_resolution if gid == grievance_id else None

    mr_translation = "पाण्याची फुटलेली पाइपलाइन बदलली असून पाणीपुरवठा सुरू केला आहे."
    llm = _StubTranslatorLLM(mr_translation)

    monkeypatch.setattr(ai_api_mod, "GrievanceRepository", _FakeGrievanceRepo)
    monkeypatch.setattr(ai_api_mod, "GrievanceFeedbackRepository", _FakeFeedbackRepo)
    monkeypatch.setattr(
        ai_api_mod, "get_settings", lambda: Settings(_env_file=None, llm_provider="ollama")
    )
    app.dependency_overrides[get_reference_db] = lambda: fake_session
    app.dependency_overrides[ai_api_mod.get_resolution_translation_llm_client] = lambda: llm

    try:
        with TestClient(app) as client:
            # 1. Unauthenticated -> 401
            assert client.get(f"/api/v1/ai/grievances/{grievance_id}/resolution-speech-text").status_code == 401

            # 2. Non-owning citizen -> 404
            app.dependency_overrides[get_current_user] = lambda: AuthenticatedUserContext(
                user_id=other_citizen_id,
                display_name="Other Citizen",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.MARATHI,
                taluka_name="Nanded",
                is_active=True,
            )
            assert client.get(f"/api/v1/ai/grievances/{grievance_id}/resolution-speech-text").status_code == 404

            # 3. Owning citizen -> 200 translated playback text, DB session released, stored text UNCHANGED
            app.dependency_overrides[get_current_user] = lambda: AuthenticatedUserContext(
                user_id=citizen_id,
                display_name="Owner Citizen",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.MARATHI,
                taluka_name="Nanded",
                is_active=True,
            )
            res = client.get(f"/api/v1/ai/grievances/{grievance_id}/resolution-speech-text")
            assert res.status_code == 200
            body = res.json()
            assert body["original_language"] == "mr"
            assert body["playback_language"] == "mr"
            assert body["playback_text"] == mr_translation
            assert body["translated"] is True
            assert body["original_text_preserved"] is True
            assert fake_session.closed is True
            assert fake_resolution.public_resolution_summary == stored_summary
    finally:
        app.dependency_overrides.clear()
