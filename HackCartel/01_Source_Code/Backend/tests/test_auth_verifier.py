from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
import json
from types import SimpleNamespace
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
import pytest

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings, get_settings
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.main import app
import scripts.verify_auth as verify_auth_module
from scripts.verify_auth import (
    DOCKER_MANDATORY_CHECKS,
    OFFLINE_MANDATORY_CHECKS,
    VerificationResults,
    _check_unconfigured_auth,
    verify_auth,
)


def _signed_synthetic_setup():
    user_id = uuid.uuid4()
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": "reg-kid-1", "use": "sig", "alg": "ES256"})
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "iss": "https://synthetic-reg.supabase.co/auth/v1",
            "sub": str(user_id),
            "aud": "authenticated",
            "role": "authenticated",
            "iat": int((now - timedelta(seconds=5)).timestamp()),
            "exp": int((now + timedelta(seconds=300)).timestamp()),
        },
        priv,
        algorithm="ES256",
        headers={"kid": "reg-kid-1"},
    )
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-reg.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    jwks_client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json={"keys": [pub_jwk]})
            )
        ),
    )
    verifier = SupabaseJwtVerifier(settings=settings, jwks_client=jwks_client)
    profile = SimpleNamespace(
        id=user_id,
        display_name="Canary Citizen Name",
        platform_role="CITIZEN",
        preferred_language="mr",
        taluka_name=None,
        is_active=True,
    )
    return user_id, token, verifier, profile


def test_auth_verifier_results_rejects_skipped_and_failed_checks():
    results = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    for check in OFFLINE_MANDATORY_CHECKS:
        results.record(check, True)
    assert results.complete()

    results.record("missing_token_401", None)
    assert not results.complete()

    results.record("missing_token_401", False)
    assert not results.complete()


def test_auth_verifier_docker_requires_docker_checks():
    results = VerificationResults(DOCKER_MANDATORY_CHECKS)
    for check in OFFLINE_MANDATORY_CHECKS:
        results.record(check, True)
    assert not results.complete()


def test_verify_auth_offline_clean_environment_and_repeatability(monkeypatch):
    for key in (
        "SUPABASE_URL",
        "SUPABASE_JWT_ISSUER",
        "SUPABASE_JWKS_URL",
        "SUPABASE_PUBLISHABLE_KEY",
        "SUPABASE_SECRET_KEY",
        "SUPABASE_AUTH_VERIFICATION_MODE",
        "SUPABASE_JWT_AUDIENCE",
        "SUPABASE_JWT_ALLOWED_ALGORITHMS",
    ):
        monkeypatch.delenv(key, raising=False)

    # AUTH-REG-01 & AUTH-REG-07: clean env and repeated same-process runs
    for _ in range(2):
        buffer = io.StringIO()
        assert verify_auth(mode="offline", output=buffer) == 0
        text = buffer.getvalue()
        assert "unconfigured_auth_503                  PASS" in text
        assert "Mandatory checks passed: 10/10" in text
        assert "FINAL RESULT: PASS" in text


def test_verify_auth_isolated_from_env_vars_dotenv_and_cached_state(
    monkeypatch,
    tmp_path,
):
    # AUTH-REG-02 & AUTH-REG-03: synthetic env vars + synthetic dotenv cannot contaminate verifier
    monkeypatch.setenv("SUPABASE_URL", "https://auth-test.invalid")
    monkeypatch.setenv("SUPABASE_JWT_ISSUER", "https://auth-test.invalid/auth/v1")
    monkeypatch.setenv(
        "SUPABASE_JWKS_URL",
        "https://auth-test.invalid/auth/v1/.well-known/jwks.json",
    )
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "pk_canary_do_not_leak")
    monkeypatch.setenv("SUPABASE_AUTH_VERIFICATION_MODE", "remote_get_user")
    monkeypatch.setenv("SUPABASE_JWT_ALLOWED_ALGORITHMS", '["RS256"]')
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:db_secret_canary@127.0.0.1:54329/fake")

    temp_env = tmp_path / ".env"
    temp_env.write_text(
        "SUPABASE_URL=https://dotenv-canary.invalid\n"
        "SUPABASE_JWT_ISSUER=https://dotenv-canary.invalid/auth/v1\n"
        "SUPABASE_PUBLISHABLE_KEY=pk_dotenv_canary\n",
        encoding="utf-8",
    )

    # AUTH-REG-04: Prime cached Settings pointing at synthetic configured env + dotenv
    get_settings.cache_clear()
    configured_settings = Settings(_env_file=temp_env)
    assert configured_settings.resolved_supabase_jwt_issuer == "https://auth-test.invalid/auth/v1"
    monkeypatch.setattr(auth_dependencies, "get_settings", lambda: configured_settings)

    # AUTH-REG-05 & AUTH-REG-06 & AUTH-REG-16: Configured -> Verifier -> Configured works both orders
    user_id, token, verifier, profile = _signed_synthetic_setup()

    class _Repo:
        def get_profile_with_active_memberships(self, uid):
            return (profile, ()) if uid == user_id else None

    prev_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
    app.dependency_overrides[auth_dependencies.get_identity_repository] = lambda: _Repo()
    try:
        client = TestClient(app)
        before_res = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert before_res.status_code == 200
        assert before_res.json()["user_id"] == str(user_id)

        buffer = io.StringIO()
        assert verify_auth(mode="offline", output=buffer) == 0
        output_text = buffer.getvalue()
        assert "unconfigured_auth_503                  PASS" in output_text
        # AUTH-REG-17: Canary values never leak into diagnostics
        for canary in (
            token,
            "pk_canary_do_not_leak",
            "pk_dotenv_canary",
            "db_secret_canary",
            "dotenv-canary.invalid",
            "auth-test.invalid",
            "Canary Citizen Name",
        ):
            assert canary not in output_text

        # Overrides were preserved across verify_auth -> previously configured request still works (AUTH-REG-16)
        after_res = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert after_res.status_code == 200
        assert after_res.json()["user_id"] == str(user_id)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev_overrides)
        get_settings.cache_clear()
        auth_dependencies.reset_jwt_verifier_cache()


@pytest.mark.parametrize("bad_status", [200, 401, 403, 500])
def test_fault_injection_verifier_detects_non_503_responses(bad_status):
    # Fault injection 1, 2, 3 (AUTH-REG-12, AUTH-REG-13): fake app returning 200/401/403/500 fails
    fault_app = FastAPI()

    @fault_app.get("/openapi.json")
    def _openapi():
        return app.openapi()

    @fault_app.get("/api/v1/auth/me")
    def _broken_me(request=None):
        if bad_status == 200:
            return {"user_id": str(uuid.uuid4()), "platform_role": "ADMIN"}
        return JSONResponse(status_code=bad_status, content={"error": {"code": "WRONG"}})

    buffer = io.StringIO()
    exit_code = verify_auth(mode="offline", output=buffer, application=fault_app)
    out = buffer.getvalue()
    assert exit_code == 1
    assert "unconfigured_auth_503                  FAIL" in out
    assert "FINAL RESULT: FAIL" in out


def test_fault_injection_detects_leaked_settings_and_sensitive_body_and_exception(monkeypatch):
    # Fault injection 8 & 10: leaked configured settings returning sensitive canary
    fault_app = FastAPI()

    @fault_app.get("/api/v1/auth/me")
    def _leaky_503():
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "AUTH_SERVICE_UNAVAILABLE", "leak": "unconfigured-issuer.invalid"}},
        )

    results = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    _check_unconfigured_auth(TestClient(fault_app), results, application=fault_app)
    assert results.checks["unconfigured_auth_503"] is False
    assert "leaked=True" in results.diagnostics.get("unconfigured_auth_503", "")

    # Fault injection 9 & AUTH-REG-14 & AUTH-REG-15: unexpected exception fails safely & restores state
    marker_settings = Settings(_env_file=None)
    orig_get_settings = auth_dependencies.get_settings
    orig_factory = api_dependencies.get_session_factory
    auth_dependencies.get_settings = lambda: marker_settings
    prev_overrides = dict(app.dependency_overrides)

    def _boom(*_args, **_kwargs):
        raise RuntimeError("SECRET_CANARY_DO_NOT_PRINT")

    monkeypatch.setattr(verify_auth_module, "_run_offline_checks", _boom)
    buf = io.StringIO()
    try:
        code = verify_auth(mode="offline", output=buf)
        assert code == 1
        report = buf.getvalue()
        assert "SECRET_CANARY_DO_NOT_PRINT" not in report
        assert "RuntimeError" in report
        assert "FINAL RESULT: FAIL" in report
        # Verify state remained clean
        assert auth_dependencies.get_settings() is marker_settings
        assert api_dependencies.get_session_factory is orig_factory
        assert dict(app.dependency_overrides) == prev_overrides
    finally:
        auth_dependencies.get_settings = orig_get_settings
        auth_dependencies.reset_jwt_verifier_cache()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev_overrides)


def test_fault_injection_state_restoration_on_exception_inside_unconfigured_check(monkeypatch):
    # AUTH-REG-15: Exception directly inside isolated context still restores overrides & globals
    sentinel_override_key = lambda: None
    sentinel_val = lambda: "keep-me"
    app.dependency_overrides[sentinel_override_key] = sentinel_val
    orig_settings_fn = auth_dependencies.get_settings
    orig_factory = api_dependencies.get_session_factory

    def _exploding_client_get(*_args, **_kwargs):
        raise RuntimeError("SENSITIVE_DIAGNOSTIC_CANARY")

    client = TestClient(app)
    monkeypatch.setattr(client, "get", _exploding_client_get)
    results = VerificationResults(OFFLINE_MANDATORY_CHECKS)
    try:
        _check_unconfigured_auth(client, results, application=app)
        assert results.checks["unconfigured_auth_503"] is False
        assert "RuntimeError" in results.diagnostics.get("unconfigured_auth_503", "")
        assert "SENSITIVE_DIAGNOSTIC_CANARY" not in results.diagnostics.get("unconfigured_auth_503", "")
        assert auth_dependencies.get_settings is orig_settings_fn
        assert api_dependencies.get_session_factory is orig_factory
        assert app.dependency_overrides.get(sentinel_override_key) is sentinel_val
    finally:
        app.dependency_overrides.pop(sentinel_override_key, None)
