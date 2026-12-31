import io
import wave
import httpx
import pytest
from backend.app.intelligence.speech.sarvam_client import transcribe, SpeechUnavailable
from backend.app.intelligence.speech.transcribe import draft_from_audio


def wav(seconds=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(b"\0\0" * 16000 * seconds)
    return buf.getvalue()


@pytest.mark.parametrize("locale,phrase", [("mr-IN", "समस्या सुटली नाही"),
                                           ("hi-IN", "ठीक नहीं हुआ"),
                                           ("en-IN", "not resolved")])
def test_editable_transcript(locale, phrase):
    def handler(request):
        assert request.headers["api-subscription-key"] == "test-key"
        return httpx.Response(200, json={"transcript": phrase, "language_code": locale})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(wav(), "audio/wav", locale, True, "test-key", client)
    assert result.text == phrase and result.editable


@pytest.mark.parametrize("mime,consent,seconds", [("audio/webm", True, 1),
                                                  ("audio/wav", False, 1),
                                                  ("audio/wav", True, 31)])
def test_invalid_audio_never_sent(mime, consent, seconds):
    def fail(request):
        pytest.fail("Provider must not be called")
    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(ValueError):
            transcribe(wav(seconds), mime, "en-IN", consent, "test-key", client)


def test_failure_offers_text():
    def handler(request):
        raise httpx.ReadTimeout("timeout", request=request)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = draft_from_audio(audio=wav(), mime="audio/wav", locale="en-IN",
                                  consent=True, api_key="test-key", client=client)
    assert result["fallback"] == "text_or_retry" and result["transcript"] is None


def test_speech_transcribe_endpoint_rbac_validation_fallback_and_intake_handoff(monkeypatch):
    import uuid
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.memory import MemorySaver

    import backend.app.api.v1.ai as ai_api_mod
    from backend.app.api.auth_dependencies import get_current_user
    from backend.app.core.config import Settings
    from backend.app.database.catalog import load_catalog
    from backend.app.intelligence.orchestration import CatalogPolicyMasterAdapter
    from backend.app.main import app
    from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
    from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
    from backend.app.services.ai_orchestration import AIOrchestrationService

    citizen = AuthenticatedUserContext(
        user_id=uuid.UUID("60000000-0000-4000-8000-000000000701"),
        display_name="Voice Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Hadgaon",
        is_active=True,
    )
    staff = AuthenticatedUserContext(
        user_id=uuid.UUID("60000000-0000-4000-8000-000000000702"),
        display_name="Staff User",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id="D002",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
    )

    class _StubLLM:
        model_name = "qwen3:8b"

        def extract_structured(self, *, system_prompt: str, user_prompt: str, schema):
            return schema.model_validate(
                {
                    "title": "हदगाव पाणी पाइपलाइन गळती",
                    "category_id": "C003",
                    "taluka_name": "Hadgaon",
                    "preferred_language": "mr",
                    "location_description": "Main chowk Hadgaon",
                    "survival_risk_signal": False,
                    "confidence": 0.94,
                    "clarification_questions": [],
                }
            )

    def _mock_sarvam_ok(request: httpx.Request) -> httpx.Response:
        assert request.headers["api-subscription-key"] == "sarvam-secret-test-key"
        return httpx.Response(
            200,
            json={
                "transcript": "हदगाव बाजारात पाण्याची पाइपलाइन फुटली आहे +91 9876543210",
                "language_code": "mr",
                "language_probability": 0.96,
            },
        )

    settings_with_key = Settings(_env_file=None, sarvam_api_key="sarvam-secret-test-key")
    assert "sarvam-secret-test-key" not in repr(settings_with_key)

    try:
        with TestClient(app) as client:
            # 1. Unauthenticated request blocked with 401
            unauth = client.post(
                "/api/v1/ai/speech/transcribe",
                data={"locale": "mr-IN", "consent": "true"},
                files={"file": ("clip.wav", wav(), "audio/wav")},
            )
            assert unauth.status_code == 401

            # 2. Staff user blocked from citizen speech route with 403
            app.dependency_overrides[get_current_user] = lambda: staff
            forbidden = client.post(
                "/api/v1/ai/speech/transcribe",
                data={"locale": "mr-IN", "consent": "true"},
                files={"file": ("clip.wav", wav(), "audio/wav")},
            )
            assert forbidden.status_code == 403

            # 3. Citizen validation guards (consent, MIME, locale, corrupt WAV, >2 MiB) -> 422
            app.dependency_overrides[get_current_user] = lambda: citizen
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: settings_with_key)

            def _fail_transport(_req):
                pytest.fail("Upstream Sarvam must not be called on invalid audio input")

            app.dependency_overrides[ai_api_mod.get_speech_httpx_client] = lambda: httpx.Client(
                transport=httpx.MockTransport(_fail_transport)
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/transcribe",
                    data={"locale": "mr-IN", "consent": "false"},
                    files={"file": ("clip.wav", wav(), "audio/wav")},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/transcribe",
                    data={"locale": "mr-IN", "consent": "true"},
                    files={"file": ("clip.webm", b"webm", "audio/webm")},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/transcribe",
                    data={"locale": "fr-FR", "consent": "true"},
                    files={"file": ("clip.wav", wav(), "audio/wav")},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/transcribe",
                    data={"locale": "mr-IN", "consent": "true"},
                    files={"file": ("bad.wav", b"not-a-wav", "audio/wav")},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/ai/speech/transcribe",
                    data={"locale": "mr-IN", "consent": "true"},
                    files={"file": ("big.wav", b"0" * (2 * 1024 * 1024 + 5), "audio/wav")},
                ).status_code
                == 422
            )

            # 4. Unconfigured SARVAM_API_KEY gracefully returns fallback=text_or_retry (HTTP 200)
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: Settings(_env_file=None, sarvam_api_key=None))
            no_key_res = client.post(
                "/api/v1/ai/speech/transcribe",
                data={"locale": "mr", "consent": "true"},
                files={"file": ("clip.wav", wav(), "audio/wav")},
            )
            assert no_key_res.status_code == 200
            no_key_body = no_key_res.json()
            assert no_key_body["fallback"] == "text_or_retry"
            assert no_key_body["complaint_text"] is None
            assert no_key_body["language"] == "mr-IN"

            # 5. Live mocked Sarvam response -> redacts spoken PII -> chains into /ai/intake/analyze & /confirm
            monkeypatch.setattr(ai_api_mod, "get_settings", lambda: settings_with_key)
            app.dependency_overrides[ai_api_mod.get_speech_httpx_client] = lambda: httpx.Client(
                transport=httpx.MockTransport(_mock_sarvam_ok)
            )
            speech_res = client.post(
                "/api/v1/ai/speech/transcribe",
                data={"locale": "auto", "consent": "true"},
                files={"file": ("clip.wav", wav(), "audio/wav")},
            )
            assert speech_res.status_code == 200
            speech_body = speech_res.json()
            assert speech_body["source"] == "voice"
            assert speech_body["editable"] is True
            assert speech_body["needs_review"] is True
            assert speech_body["language"] == "mr-IN"
            assert speech_body["language_probability"] == 0.96
            assert speech_body["language_detection_method"] == "automatic"
            assert speech_body["language_fallback_used"] is False
            assert "9876543210" not in speech_body["complaint_text"]
            assert "[REDACTED_NUMBER]" in speech_body["complaint_text"]
            assert "sarvam-secret-test-key" not in speech_res.text

            svc = AIOrchestrationService(
                master_port=CatalogPolicyMasterAdapter(load_catalog()),
                llm_client=_StubLLM(),
                checkpointer=MemorySaver(),
            )
            app.dependency_overrides[ai_api_mod.get_ai_orchestration_service] = lambda: svc
            app.dependency_overrides[ai_api_mod.get_citizen_intake_runner] = (
                lambda: lambda user, payload: svc.analyze_citizen_intake(user, payload)
            )

            analyzed = client.post(
                "/api/v1/ai/intake/analyze",
                json={
                    "raw_text": speech_body["complaint_text"],
                    "locale": "mr",
                },
            )
            assert analyzed.status_code == 200
            analyzed_body = analyzed.json()
            assert analyzed_body["status"] == "AWAITING_CONFIRMATION"
            assert analyzed_body["draft"]["department_id"] == "D002"
            assert "a02" not in analyzed_body
            assert "trace" not in analyzed_body

            confirmed = client.post(
                f"/api/v1/ai/intake/{analyzed_body['thread_id']}/confirm",
                json={"confirmed": True},
            )
            assert confirmed.status_code == 200
            assert confirmed.json()["submission_ready"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "language,phrase",
    [
        ("mr-IN", "माझ्या गावात पाणी येत नाही"),
        ("hi-IN", "मेरे गाँव में पानी नहीं आ रहा है"),
        ("en-IN", "There is no water in my village"),
    ],
)
def test_automatic_language_detection(language, phrase):
    def handler(request):
        assert request.url.path == "/speech-to-text"
        assert request.headers["api-subscription-key"] == "test-key"

        body = request.read()
        assert b'name="language_code"\r\n\r\nunknown' in body

        return httpx.Response(
            200,
            json={
                "transcript": phrase,
                "language_code": language,
                "language_probability": 0.96,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(
            wav(), "audio/wav", "auto", True, "test-key", client
        )

    assert result.text == phrase
    assert result.language == language
    assert result.language_probability == 0.96
    assert result.language_detection_method == "automatic"
    assert result.language_fallback_used is False
    assert result.editable is True


def test_automatic_detection_unsupported_language():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "transcript": "ગુજરાતીમાં ફરિયાદ",
                "language_code": "gu-IN",
                "language_probability": 0.99,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transcribe(
            wav(), "audio/wav", "auto", True, "test-key", client
        )

    assert result.language is None
    assert result.language_fallback_used is True
    assert result.language_probability == 0.99


@pytest.mark.parametrize(
    "transcript,expected",
    [
        (
            "हदगाव बाजारात पाण्याची पाइपलाइन फुटली आहे. कृपया त्वरित दुरुस्ती करा.",
            "हदगाव बाजारात पाण्याची पाइपलाइन फुटली आहे",
        ),
        (
            "मुख्य सड़क पर नाली बंद है। पानी घर के सामने भर गया है।",
            "मुख्य सड़क पर नाली बंद है",
        ),
        (
            "broken streetlight near bus stand! Please fix soon.",
            "Broken streetlight near bus stand",
        ),
        ("   ", None),
        (None, None),
    ],
)
def test_generate_title_from_transcript_multilingual(transcript, expected):
    from backend.app.intelligence.speech.title_generator import (
        generate_title_from_transcript,
    )

    assert generate_title_from_transcript(transcript) == expected


def test_generate_title_redacts_pii_and_respects_max_length():
    from backend.app.intelligence.speech.title_generator import (
        generate_title_from_transcript,
    )

    raw = "Water pipeline burst near school call +91 9876543210 immediately " + ("repair " * 25)
    title = generate_title_from_transcript(raw, max_length=80)
    assert title is not None
    assert len(title) <= 80
    assert title.endswith("...")
    assert "9876543210" not in title


def test_transcribe_endpoint_returns_redacted_suggested_title(monkeypatch):
    import uuid
    from fastapi.testclient import TestClient

    import backend.app.api.v1.ai as ai_api_mod
    from backend.app.api.auth_dependencies import get_current_user
    from backend.app.core.config import Settings
    from backend.app.main import app
    from backend.app.schemas.auth import AuthenticatedUserContext
    from backend.app.schemas.identity import PlatformRole, PreferredLanguage

    citizen = AuthenticatedUserContext(
        user_id=uuid.UUID("60000000-0000-4000-8000-000000000799"),
        display_name="Title Voice Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Nanded",
        is_active=True,
    )

    def _mock_ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "transcript": "नांदेड मध्ये पाण्याची पाइपलाइन फुटली आहे। माझा नंबर 9876543210.",
                "language_code": "mr-IN",
                "language_probability": 0.94,
            },
        )

    app.dependency_overrides[get_current_user] = lambda: citizen
    monkeypatch.setattr(
        ai_api_mod, "get_settings", lambda: Settings(_env_file=None, sarvam_api_key="sarvam-test-key")
    )
    app.dependency_overrides[ai_api_mod.get_speech_httpx_client] = lambda: httpx.Client(
        transport=httpx.MockTransport(_mock_ok)
    )
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/ai/speech/transcribe",
                data={"locale": "auto", "consent": "true"},
                files={"file": ("clip.wav", wav(), "audio/wav")},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["suggested_title"] == "नांदेड मध्ये पाण्याची पाइपलाइन फुटली आहे"
            assert "9876543210" not in (body["suggested_title"] or "")
            assert body["needs_review"] is True
            assert body["editable"] is True
    finally:
        app.dependency_overrides.clear()
