"""Offline mocked tests for Sarvam TTS adapter and /api/v1/ai/speech/synthesize."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest

import backend.app.api.v1.ai as ai_api_mod
from backend.app.api.auth_dependencies import get_current_user
from backend.app.api.dependencies import get_reference_db
from backend.app.core.config import Settings
from backend.app.intelligence.speech.sarvam_tts import (
    MAX_AUDIO_BYTES,
    MAX_TTS_CHARS,
    SARVAM_TTS_URL,
    TTSUnavailable,
    synthesize_speech,
)
from backend.app.main import app
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage

SAMPLE_WAV_BYTES = b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
SAMPLE_WAV_B64 = base64.b64encode(SAMPLE_WAV_BYTES).decode("ascii")


class _StubTranslatorLLM:
    def __init__(self, output_text: str) -> None:
        self.model_name = "qwen3:8b"
        self._output_text = output_text
        self.calls: list[str] = []

    def extract_structured(self, *, system_prompt: str, user_prompt: str, schema):
        self.calls.append(user_prompt)
        return schema.model_validate({"translated_text": self._output_text})


@pytest.mark.parametrize(
    "lang,locale,text,expected_speaker",
    [
        ("mr", "mr-IN", "नमस्कार! मी साथी आहे.", "priya"),
        ("hi", "hi-IN", "नमस्ते! मैं साथी हूँ।", "priya"),
        ("en", "en-IN", "Hello! I am Saathi.", "shubh"),
    ],
)
def test_sarvam_tts_adapter_multilingual_contract(lang, locale, text, expected_speaker):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert str(request.url) == SARVAM_TTS_URL
        assert request.method == "POST"
        assert request.headers["api-subscription-key"] == "secret-test-key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["text"] == text
        assert body["language_code"] == locale
        assert body["model"] == "bulbul:v3"
        assert body["speaker"] == expected_speaker
        assert body["output_audio_codec"] == "wav"
        assert "pitch" not in body
        assert "loudness" not in body
        return httpx.Response(200, json={"request_id": "req-1", "audios": [SAMPLE_WAV_B64]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = synthesize_speech(
            text=text,
            language=lang,
            api_key="secret-test-key",
            client=client,
            sleep_fn=lambda _s: None,
        )

    assert len(captured) == 1
    assert result.provider == "sarvam"
    assert result.language == lang
    assert result.locale == locale
    assert result.model == "bulbul:v3"
    assert result.speaker == expected_speaker
    assert result.content_type == "audio/wav"
    assert base64.b64decode(result.audio_base64) == SAMPLE_WAV_BYTES


@pytest.mark.parametrize(
    "lang,text,expected_reason",
    [
        ("mr", "English text must not be sent to Marathi voice.", "language_script_mismatch"),
        ("hi", "English text must not be sent to Hindi voice.", "language_script_mismatch"),
        ("en", "नमस्कार ही मराठी तक्रार आहे.", "language_script_mismatch"),
        ("fr", "Bonjour", "unsupported_language"),
        ("mr", "   ", "empty_text"),
        ("mr", "अ" * (MAX_TTS_CHARS + 1), "text_too_long"),
    ],
)
def test_sarvam_tts_rejects_invalid_input_without_calling_provider(lang, text, expected_reason):
    def fail(_request: httpx.Request) -> httpx.Response:
        pytest.fail("Sarvam TTS must not be called for invalid input")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(TTSUnavailable) as exc_info:
            synthesize_speech(
                text=text,
                language=lang,
                api_key="secret-test-key",
                client=client,
            )
    assert exc_info.value.reason == expected_reason


def test_sarvam_tts_missing_key_never_calls_provider():
    def fail(_request: httpx.Request) -> httpx.Response:
        pytest.fail("Sarvam TTS must not be called without API key")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(TTSUnavailable) as exc_info:
            synthesize_speech(
                text="नमस्कार!",
                language="mr",
                api_key="   ",
                client=client,
            )
    assert exc_info.value.reason == "provider_not_configured"


def test_sarvam_tts_bounded_retries_and_no_retry_on_4xx():
    attempts = 0
    sleeps: list[float] = []

    def flaky_timeout(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json={"request_id": "req-2", "audios": [SAMPLE_WAV_B64]})

    with httpx.Client(transport=httpx.MockTransport(flaky_timeout)) as client:
        res = synthesize_speech(
            text="नमस्कार!",
            language="mr",
            api_key="secret-test-key",
            client=client,
            max_retries=1,
            sleep_fn=sleeps.append,
        )
    assert res.audio_base64 == SAMPLE_WAV_B64
    assert attempts == 2
    assert len(sleeps) == 1

    # Persistent 503 exhausts bounded retry budget (max_retries=1 -> 2 total attempts)
    attempts = 0

    def always_503(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "unavailable"})

    with httpx.Client(transport=httpx.MockTransport(always_503)) as client:
        with pytest.raises(TTSUnavailable) as exc_info:
            synthesize_speech(
                text="नमस्ते!",
                language="hi",
                api_key="secret-test-key",
                client=client,
                max_retries=1,
                sleep_fn=lambda _s: None,
            )
    assert exc_info.value.reason == "provider_unavailable"
    assert attempts == 2

    # 401 auth error must NOT be retried
    attempts = 0

    def auth_401(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    with httpx.Client(transport=httpx.MockTransport(auth_401)) as client:
        with pytest.raises(TTSUnavailable) as exc_info:
            synthesize_speech(
                text="Hello!",
                language="en",
                api_key="bad-key",
                client=client,
                max_retries=2,
                sleep_fn=lambda _s: None,
            )
    assert exc_info.value.reason == "provider_rejected_request"
    assert attempts == 1


@pytest.mark.parametrize(
    "response_body",
    [
        "not-json",
        {},
        {"audios": []},
        {"audios": ["not!valid!base64"]},
        {"audios": [base64.b64encode(b"x" * (MAX_AUDIO_BYTES + 1)).decode("ascii")]},
    ],
)
def test_sarvam_tts_rejects_invalid_audio_responses(response_body):
    def handler(_request: httpx.Request) -> httpx.Response:
        if isinstance(response_body, str):
            return httpx.Response(200, text=response_body)
        return httpx.Response(200, json=response_body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(TTSUnavailable) as exc_info:
            synthesize_speech(
                text="नमस्कार!",
                language="mr",
                api_key="secret-test-key",
                client=client,
                max_retries=0,
            )
    assert exc_info.value.reason == "invalid_audio_response"


def test_synthesize_endpoint_auth_privacy_translation_and_fallback(monkeypatch):
    citizen_id = uuid.UUID("80000000-0000-4000-8000-000000000001")
    other_citizen_id = uuid.UUID("80000000-0000-4000-8000-000000000002")
    normal_gid = uuid.UUID("80000000-0000-4000-8000-000000000010")
    sensitive_gid = uuid.UUID("80000000-0000-4000-8000-000000000011")
    hidden_gid = uuid.UUID("80000000-0000-4000-8000-000000000012")
    res_id = uuid.UUID("80000000-0000-4000-8000-000000000020")
    stored_en_summary = "Replaced the burst water pipeline section and restored supply."

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    sessions: list[_FakeSession] = []

    def _make_session():
        s = _FakeSession()
        sessions.append(s)
        return s

    grievances = {
        normal_gid: SimpleNamespace(
            id=normal_gid,
            title="हदगाव पाणी पाइपलाइन गळती 9876543210",
            original_language="mr",
            is_sensitive=False,
            identity_hiding=False,
        ),
        sensitive_gid: SimpleNamespace(
            id=sensitive_gid,
            title="संवेदनशील तक्रार",
            original_language="mr",
            is_sensitive=True,
            identity_hiding=False,
        ),
        hidden_gid: SimpleNamespace(
            id=hidden_gid,
            title="गोपनीय तक्रार",
            original_language="hi",
            is_sensitive=False,
            identity_hiding=True,
        ),
    }
    resolution = SimpleNamespace(
        id=res_id,
        grievance_id=normal_gid,
        public_resolution_summary=stored_en_summary,
        resolved_at=datetime.now(timezone.utc),
    )

    class _FakeGrievanceRepo:
        def __init__(self, _s):
            pass

        def get_for_citizen_by_id(self, cid, gid):
            if cid == citizen_id:
                return grievances.get(gid)
            return None

    class _FakeFeedbackRepo:
        def __init__(self, _s):
            pass

        def get_latest_resolution_projection(self, gid):
            return resolution if gid == normal_gid else None

    categories = {
        "C003": SimpleNamespace(
            category_id="C003",
            category="Water Supply",
            subcategory="Pipeline Leakage",
            responsible_department="Water Supply Department",
            sensitive=False,
            identity_hiding=False,
        ),
        "C017": SimpleNamespace(
            category_id="C017",
            category="Women and Child Welfare",
            subcategory="Women Safety / Harassment Concern",
            responsible_department="Women and Child Welfare Department",
            sensitive=True,
            identity_hiding=True,
        ),
    }
    talukas = {
        "nanded": SimpleNamespace(name="Nanded"),
        "hadgaon": SimpleNamespace(name="Hadgaon"),
    }

    class _FakeCategoryRepo:
        def __init__(self, _s):
            pass

        def get_with_department(self, cid):
            return categories.get(cid)

    class _FakeTalukaRepo:
        def __init__(self, _s):
            pass

        def get_by_name(self, name):
            return talukas.get(name.strip().lower())

    sarvam_calls: list[dict] = []

    def _mock_sarvam(request: httpx.Request) -> httpx.Response:
        assert request.headers["api-subscription-key"] == "sarvam-tts-secret"
        sarvam_calls.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"request_id": "req-ok", "audios": [SAMPLE_WAV_B64]})

    enabled_settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        sarvam_api_key="sarvam-tts-secret",
        sarvam_tts_enabled=True,
    )
    disabled_settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        sarvam_api_key="sarvam-tts-secret",
        sarvam_tts_enabled=False,
    )
    mr_translation = "पाण्याची फुटलेली पाइपलाइन बदलून पाणीपुरवठा पूर्ववत केला आहे."
    llm = _StubTranslatorLLM(mr_translation)

    citizen = AuthenticatedUserContext(
        user_id=citizen_id,
        display_name="Owner Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Hadgaon",
        is_active=True,
    )
    staff = AuthenticatedUserContext(
        user_id=uuid.UUID("80000000-0000-4000-8000-000000000099"),
        display_name="Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(department_id="D002", department_role=DepartmentRole.OFFICER),
        ),
    )

    monkeypatch.setattr(ai_api_mod, "GrievanceRepository", _FakeGrievanceRepo)
    monkeypatch.setattr(ai_api_mod, "GrievanceFeedbackRepository", _FakeFeedbackRepo)
    monkeypatch.setattr(ai_api_mod, "CategoryRepository", _FakeCategoryRepo)
    monkeypatch.setattr(ai_api_mod, "TalukaRepository", _FakeTalukaRepo)
    app.dependency_overrides[get_reference_db] = _make_session
    app.dependency_overrides[ai_api_mod.get_tts_httpx_client] = lambda: httpx.Client(
        transport=httpx.MockTransport(_mock_sarvam)
    )
    app.dependency_overrides[ai_api_mod.get_resolution_translation_llm_client] = lambda: llm

    try:
        with TestClient(app) as client:
            # 1. Unauthenticated -> 401
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "ui_message", "message_key": "saathi_welcome", "language": "mr"},
                ).status_code
                == 401
            )

            # 2. Staff user -> 403
            app.dependency_overrides[get_current_user] = lambda: staff
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "ui_message", "message_key": "saathi_welcome", "language": "mr"},
                ).status_code
                == 403
            )

            # 3. Non-owner citizen -> 404
            app.dependency_overrides[get_current_user] = lambda: AuthenticatedUserContext(
                user_id=other_citizen_id,
                display_name="Other Citizen",
                platform_role=PlatformRole.CITIZEN,
                preferred_language=PreferredLanguage.MARATHI,
                taluka_name="Nanded",
                is_active=True,
            )
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: enabled_settings)
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "grievance_title", "grievance_id": str(normal_gid)},
                ).status_code
                == 404
            )

            # 4. Arbitrary free-form text forbidden -> 422
            app.dependency_overrides[get_current_user] = lambda: citizen
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "ui_message", "message_key": "saathi_welcome", "language": "mr", "text": "hack"},
                ).status_code
                == 422
            )

            # 5. Feature flag OFF (default) -> safe fallback without calling Sarvam
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: disabled_settings)
            disabled_res = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "ui_message", "message_key": "saathi_welcome", "language": "mr"},
            )
            assert disabled_res.status_code == 200
            assert disabled_res.json()["available"] is False
            assert disabled_res.json()["fallback_reason"] == "tts_disabled"
            assert sarvam_calls == []

            # 6. Sensitive and identity-hiding grievances NEVER sent to Sarvam or Ollama
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: enabled_settings)
            for gid in (sensitive_gid, hidden_gid):
                s_res = client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "resolution_summary", "grievance_id": str(gid)},
                )
                assert s_res.status_code == 200
                assert s_res.json()["available"] is False
                assert s_res.json()["fallback_reason"] == "sensitive_grievance_excluded"
            assert sarvam_calls == []
            assert llm.calls == []

            # 7. UI message synthesized in Marathi -> no key leak, DB session closed
            ui_res = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "ui_message", "message_key": "saathi_welcome", "language": "mr"},
            )
            assert ui_res.status_code == 200
            ui_body = ui_res.json()
            assert ui_body["available"] is True
            assert ui_body["provider"] == "sarvam"
            assert ui_body["locale"] == "mr-IN"
            assert ui_body["audio_base64"] == SAMPLE_WAV_B64
            assert "sarvam-tts-secret" not in ui_res.text
            assert "no-store" in ui_res.headers.get("cache-control", "")
            assert sessions[-1].closed is True

            # 8. Grievance title redacts spoken PII before calling Sarvam
            title_res = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "grievance_title", "grievance_id": str(normal_gid)},
            )
            assert title_res.status_code == 200
            assert title_res.json()["available"] is True
            assert "9876543210" not in sarvam_calls[-1]["text"]

            # 9. English resolution without local translator -> refuses mr-IN TTS & never claims translation
            app.dependency_overrides[ai_api_mod.get_resolution_translation_llm_client] = lambda: None
            no_tr_res = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "resolution_summary", "grievance_id": str(normal_gid), "language": "mr"},
            )
            assert no_tr_res.status_code == 200
            no_tr_body = no_tr_res.json()
            assert no_tr_body["available"] is False
            assert no_tr_body["translated"] is False
            assert no_tr_body["language"] == "en"
            assert no_tr_body["fallback_reason"] == "local_translation_provider_unavailable"
            assert len(sarvam_calls) == 2

            # 10. English resolution with local Ollama translation -> translates, synthesizes mr-IN, preserves stored summary
            app.dependency_overrides[ai_api_mod.get_resolution_translation_llm_client] = lambda: llm
            tr_res = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "resolution_summary", "grievance_id": str(normal_gid), "language": "mr"},
            )
            assert tr_res.status_code == 200
            tr_body = tr_res.json()
            assert tr_body["available"] is True
            assert tr_body["translated"] is True
            assert tr_body["original_text_preserved"] is True
            assert tr_body["locale"] == "mr-IN"
            assert sarvam_calls[-1]["text"] == mr_translation
            assert resolution.public_resolution_summary == stored_en_summary
            assert sessions[-1].closed is True

            # 11. Allowlisted voice_captured & voice_captured_segment UI messages work in mr/hi/en
            for key in ("voice_captured", "voice_captured_segment"):
                for lang, locale in (("mr", "mr-IN"), ("hi", "hi-IN"), ("en", "en-IN")):
                    vc_res = client.post(
                        "/api/v1/ai/speech/synthesize",
                        json={"kind": "ui_message", "message_key": key, "language": lang},
                    )
                    assert vc_res.status_code == 200
                    vc_body = vc_res.json()
                    assert vc_body["available"] is True
                    assert vc_body["locale"] == locale
                    assert vc_body["language"] == lang

            # 12. submission_confirmation uses actual persisted DB record fields & genuine target-language text
            grievances[normal_gid].tracking_number = "NS-2027-000123"
            grievances[normal_gid].status = "SUBMITTED"
            grievances[normal_gid].department_name = "Water Supply Department"
            grievances[normal_gid].sla_days = 7

            for lang, locale, expected_phrase, expected_status in (
                ("hi", "hi-IN", "आपकी शिकायत दर्ज कर ली गई है", "दर्ज की गई"),
                ("mr", "mr-IN", "तुमची तक्रार नोंदवली गेली आहे", "नोंदवली"),
                ("en", "en-IN", "Your grievance has been submitted", "Submitted"),
            ):
                sc_res = client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={
                        "kind": "submission_confirmation",
                        "grievance_id": str(normal_gid),
                        "language": lang,
                    },
                )
                assert sc_res.status_code == 200
                sc_body = sc_res.json()
                assert sc_body["available"] is True
                assert sc_body["locale"] == locale
                assert sc_body["language"] == lang
                sent_text = sarvam_calls[-1]["text"]
                assert expected_phrase in sent_text
                assert expected_status in sent_text
                assert "NS-2027-000123" in sent_text
                assert "Water Supply Department" in sent_text
                assert "7" in sent_text

            # 13. submission_confirmation excludes sensitive and identity-hiding grievances
            calls_before_sensitive = len(sarvam_calls)
            for gid in (sensitive_gid, hidden_gid):
                s_sc = client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "submission_confirmation", "grievance_id": str(gid)},
                )
                assert s_sc.status_code == 200
                assert s_sc.json()["available"] is False
                assert s_sc.json()["fallback_reason"] == "sensitive_grievance_excluded"
            assert len(sarvam_calls) == calls_before_sensitive

            # 14. Failed/unavailable Hindi translation never mislabels English resolution as hi-IN
            app.dependency_overrides[ai_api_mod.get_resolution_translation_llm_client] = lambda: None
            no_hi_tr = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "resolution_summary", "grievance_id": str(normal_gid), "language": "hi"},
            )
            assert no_hi_tr.status_code == 200
            no_hi_body = no_hi_tr.json()
            assert no_hi_body["available"] is False
            assert no_hi_body["translated"] is False
            assert no_hi_body["language"] == "en"
            assert no_hi_body["locale"] == "en-IN"
            assert len(sarvam_calls) == calls_before_sensitive

            # 15. Static chat analysis/status messages work in mr/hi/en
            for key in (
                "chat_analyzing",
                "chat_more_detail",
                "chat_prepared_fallback",
                "chat_policy_passed",
                "chat_policy_invalid",
                "chat_tracking_loading",
                "chat_tracking_not_found",
            ):
                for lang, locale in (("mr", "mr-IN"), ("hi", "hi-IN")):
                    c_res = client.post(
                        "/api/v1/ai/speech/synthesize",
                        json={"kind": "ui_message", "message_key": key, "language": lang},
                    )
                    assert c_res.status_code == 200
                    assert c_res.json()["available"] is True
                    assert c_res.json()["locale"] == locale

            # 16. Master-grounded draft_summary localizes category/district & preserves department proper noun
            ds_mr = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "draft_summary", "category_id": "C003", "taluka_name": "Nanded", "language": "mr"},
            )
            assert ds_mr.status_code == 200
            assert ds_mr.json()["available"] is True
            assert ds_mr.json()["locale"] == "mr-IN"
            assert "पाणीपुरवठा" in sarvam_calls[-1]["text"]
            assert "Water Supply Department" in sarvam_calls[-1]["text"]
            assert "नांदेड जिल्हा" in sarvam_calls[-1]["text"]
            assert "Nanded, Nanded" not in sarvam_calls[-1]["text"]

            ds_hi = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "draft_summary", "category_id": "C003", "taluka_name": "Hadgaon", "language": "hi"},
            )
            assert ds_hi.status_code == 200
            assert ds_hi.json()["available"] is True
            assert ds_hi.json()["locale"] == "hi-IN"
            assert "जल आपूर्ति" in sarvam_calls[-1]["text"]
            assert "Water Supply Department" in sarvam_calls[-1]["text"]
            assert "Hadgaon, नांदेड जिला" in sarvam_calls[-1]["text"]

            # 17. Sensitive draft category never sent to Sarvam; unknown/arbitrary text rejected
            calls_before_ds_guard = len(sarvam_calls)
            ds_sens = client.post(
                "/api/v1/ai/speech/synthesize",
                json={"kind": "draft_summary", "category_id": "C017", "taluka_name": "Nanded", "language": "mr"},
            )
            assert ds_sens.status_code == 200
            assert ds_sens.json()["available"] is False
            assert ds_sens.json()["fallback_reason"] == "sensitive_grievance_excluded"
            assert len(sarvam_calls) == calls_before_ds_guard

            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "draft_summary", "category_id": "C999", "language": "mr"},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "draft_summary", "category_id": "C003", "taluka_name": "FreeFormSecret", "language": "mr"},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/synthesize",
                    json={"kind": "draft_summary", "category_id": "C003", "language": "mr", "description": "raw text"},
                ).status_code
                == 422
            )
    finally:
        app.dependency_overrides.clear()


def test_build_submission_confirmation_never_invents_missing_fields():
    from backend.app.intelligence.speech.sarvam_tts import build_submission_confirmation_text

    hi_minimal = build_submission_confirmation_text(
        language="hi",
        tracking_number="NS-2027-000999",
        status="SUBMITTED",
        department_name=None,
        sla_days=None,
    )
    assert "NS-2027-000999" in hi_minimal
    assert "दर्ज की गई" in hi_minimal
    assert "विभाग" not in hi_minimal
    assert "समय सीमा" not in hi_minimal
    assert "समाधान हुआ" not in hi_minimal
