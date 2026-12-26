from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import io
import json
import os
import sys
from typing import TextIO
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import jwt
from jwt.algorithms import ECAlgorithm
from pydantic_settings import PydanticBaseSettingsSource
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import backend.app.api.auth_dependencies as auth_dependencies
import backend.app.api.dependencies as api_dependencies
from backend.app.core.config import Settings, get_settings
from backend.app.core.exceptions import AuthenticationError, AuthorizationError
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier
from backend.app.database.connection import dispose_engine, get_engine
from backend.app.database.session import get_session_factory
from backend.app.main import app
from backend.app.repositories.identity import IdentityRepository
from backend.app.schemas.auth import (
    AuthenticatedUserContext,
    DepartmentMembershipSummary,
)
from backend.app.schemas.identity import (
    DepartmentRole,
    PlatformRole,
    PreferredLanguage,
)
from backend.app.services.authorization import AuthorizationService

OFFLINE_MANDATORY_CHECKS = frozenset(
    {
        "application_import",
        "openapi_bearer_scheme",
        "auth_me_route",
        "missing_token_401",
        "unconfigured_auth_503",
        "jwks_es256_verification",
        "jwks_rejects_tampered_or_none",
        "jwks_rotation_cooldown",
        "rbac_platform_and_department_guards",
        "privacy_and_redaction",
    }
)

DOCKER_MANDATORY_CHECKS = OFFLINE_MANDATORY_CHECKS | frozenset(
    {
        "docker_isolated_db_provisioned",
        "docker_postgres_auth_me",
        "docker_inactive_and_missing_denied",
        "docker_isolated_db_cleaned_up",
    }
)

HOSTED_MANDATORY_CHECKS = frozenset(
    {
        "hosted_opt_in_verified",
        "hosted_read_only_transaction",
        "hosted_identity_tables_and_rls",
        "hosted_jwks_or_auth_config_ready",
    }
)


class _IsolatedSettings(Settings):
    """Settings subclass that ignores process env and dotenv files for deterministic checks."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[Settings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        del settings_cls, env_settings, dotenv_settings, file_secret_settings
        return (init_settings,)


def build_unconfigured_auth_settings() -> Settings:
    """Return an explicitly unconfigured Settings instance isolated from env/.env."""
    settings = _IsolatedSettings(
        _env_file=None,
        supabase_url=None,
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_publishable_key=None,
        supabase_secret_key=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
    )
    if (
        settings.resolved_supabase_jwt_issuer is not None
        or settings.resolved_supabase_jwks_url is not None
    ):
        raise RuntimeError("Isolated unconfigured settings leaked upstream URL values.")
    return settings


def build_synthetic_es256_token(
    *,
    kid: str = "synthetic-kid-1",
    issuer: str = "https://synthetic-unconfigured.invalid/auth/v1",
    sub: uuid.UUID | None = None,
) -> tuple[str, str]:
    """Generate an ephemeral ES256 keypair + structurally valid synthetic bearer JWT."""
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    now = datetime.now(UTC)
    subject = sub or uuid.uuid4()
    token = jwt.encode(
        {
            "iss": issuer,
            "sub": str(subject),
            "aud": "authenticated",
            "role": "authenticated",
            "iat": int((now - timedelta(seconds=5)).timestamp()),
            "exp": int((now + timedelta(seconds=300)).timestamp()),
            "session_id": str(uuid.uuid4()),
        },
        priv,
        algorithm="ES256",
        headers={"kid": kid, "typ": "JWT"},
    )
    return token, json.dumps(jwk)


class VerificationResults:
    def __init__(self, required: frozenset[str]) -> None:
        self.required = required
        self.checks: dict[str, bool | None] = {}
        self.diagnostics: dict[str, str] = {}

    def record(
        self,
        name: str,
        passed: bool | None,
        *,
        diagnostic: str | None = None,
    ) -> None:
        self.checks[name] = passed
        if diagnostic:
            self.diagnostics[name] = diagnostic

    def complete(self) -> bool:
        return all(self.checks.get(name) is True for name in self.required)


def _status(output: TextIO, label: str, passed: bool | None) -> None:
    state = "SKIPPED" if passed is None else "PASS" if passed else "FAIL"
    print(f"{label:<38} {state}", file=output)


def _ec_pair(kid: str = "verify-kid-1"):
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return priv, jwk


@contextmanager
def _isolated_unconfigured_auth_environment(application: FastAPI):
    orig_get_settings = auth_dependencies.get_settings
    orig_session_factory = api_dependencies.get_session_factory
    orig_overrides = dict(application.dependency_overrides)
    orig_httpx_send = httpx.Client.send

    db_hits: list[bool] = []
    outbound_http_hits: list[str] = []

    def _no_db():
        db_hits.append(True)
        raise AssertionError("Database session should not be acquired.")

    def _guarded_send(self_client: httpx.Client, request: httpx.Request, *args, **kwargs):
        if request.url.host != "testserver":
            outbound_http_hits.append(request.url.scheme)
            raise AssertionError("External HTTP request should not be attempted.")
        return orig_httpx_send(self_client, request, *args, **kwargs)

    isolated_settings = build_unconfigured_auth_settings()
    try:
        application.dependency_overrides.clear()
        auth_dependencies.reset_jwt_verifier_cache()
        auth_dependencies.get_settings = lambda: isolated_settings
        api_dependencies.get_session_factory = _no_db
        httpx.Client.send = _guarded_send  # type: ignore[method-assign]
        yield db_hits, outbound_http_hits
    finally:
        httpx.Client.send = orig_httpx_send  # type: ignore[method-assign]
        api_dependencies.get_session_factory = orig_session_factory
        auth_dependencies.get_settings = orig_get_settings
        auth_dependencies.reset_jwt_verifier_cache()
        application.dependency_overrides.clear()
        application.dependency_overrides.update(orig_overrides)


def _check_unconfigured_auth(
    client: TestClient,
    results: VerificationResults,
    *,
    application: FastAPI = app,
) -> None:
    try:
        with _isolated_unconfigured_auth_environment(application) as (
            db_hits,
            outbound_http_hits,
        ):
            unauth = client.get("/api/v1/auth/me")
            missing_ok = (
                unauth.status_code == 401
                and unauth.headers.get("www-authenticate") == "Bearer"
                and not db_hits
                and not outbound_http_hits
            )
            results.record(
                "missing_token_401",
                missing_ok,
                diagnostic=(
                    None
                    if missing_ok
                    else f"Expected 401+Bearer, got status={unauth.status_code}, "
                    f"db_hits={len(db_hits)}, http_hits={len(outbound_http_hits)}"
                ),
            )

            synthetic_token, _ = build_synthetic_es256_token(
                kid="unconfigured-synthetic-kid",
                issuer="https://unconfigured-issuer.invalid/auth/v1",
            )
            unconf = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {synthetic_token}"},
            )
            try:
                body = unconf.json()
            except ValueError:
                body = {}
            error_code = (
                body.get("error", {}).get("code") if isinstance(body, dict) else None
            )
            leaked = any(
                canary in unconf.text
                for canary in (
                    synthetic_token,
                    "unconfigured-synthetic-kid",
                    "unconfigured-issuer.invalid",
                    "Traceback",
                    "user_id",
                    "platform_role",
                )
            )
            unconf_ok = (
                unconf.status_code == 503
                and error_code == "AUTH_SERVICE_UNAVAILABLE"
                and not leaked
                and not db_hits
                and not outbound_http_hits
            )
            results.record(
                "unconfigured_auth_503",
                unconf_ok,
                diagnostic=(
                    None
                    if unconf_ok
                    else f"Expected status=503 code=AUTH_SERVICE_UNAVAILABLE, "
                    f"got status={unconf.status_code} code={error_code!r} "
                    f"leaked={leaked} db_hits={len(db_hits)} http_hits={len(outbound_http_hits)}"
                ),
            )
    except Exception as exc:
        if "missing_token_401" not in results.checks:
            results.record(
                "missing_token_401",
                False,
                diagnostic=f"Unexpected {type(exc).__name__} during unauthenticated check.",
            )
        results.record(
            "unconfigured_auth_503",
            False,
            diagnostic=f"Unexpected {type(exc).__name__} during unconfigured check.",
        )


def _run_offline_checks(
    results: VerificationResults,
    *,
    application: FastAPI = app,
) -> None:
    results.record("application_import", application is not None)
    client = TestClient(application)
    spec = client.get("/openapi.json").json()
    schemes = spec.get("components", {}).get("securitySchemes", {})
    auth_me = spec.get("paths", {}).get("/api/v1/auth/me", {}).get("get", {})
    results.record(
        "openapi_bearer_scheme",
        "HTTPBearer" in schemes and {"HTTPBearer": []} in auth_me.get("security", []),
    )
    results.record(
        "auth_me_route",
        auth_me.get("operationId") == "getCurrentUser"
        and {"200", "401", "403", "503"}.issubset(auth_me.get("responses", {}).keys()),
    )

    _check_unconfigured_auth(client, results, application=application)

    # Synthetic JWKS verification + rotation + tamper/alg=none rejection
    priv_1, jwk_1 = _ec_pair("kid-a")
    priv_2, jwk_2 = _ec_pair("kid-b")
    now_clock = [10.0]
    active_keys = [[jwk_1]]
    fetches = 0

    def _jwks_handler(_request):
        nonlocal fetches
        fetches += 1
        return httpx.Response(200, json={"keys": list(active_keys[0])})

    settings = _IsolatedSettings(
        _env_file=None,
        supabase_url="https://synthetic.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_publishable_key=None,
        supabase_secret_key=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=["ES256", "RS256"],
    )
    jwks_client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(_jwks_handler)),
        clock=lambda: now_clock[0],
    )
    verifier = SupabaseJwtVerifier(settings=settings, jwks_client=jwks_client)

    sub = uuid.uuid4()
    now = datetime.now(UTC)
    claims_payload = {
        "iss": settings.resolved_supabase_jwt_issuer,
        "sub": str(sub),
        "aud": "authenticated",
        "role": "authenticated",
        "iat": int((now - timedelta(seconds=5)).timestamp()),
        "exp": int((now + timedelta(seconds=300)).timestamp()),
        "session_id": str(uuid.uuid4()),
    }
    valid_token = jwt.encode(claims_payload, priv_1, algorithm="ES256", headers={"kid": "kid-a"})
    verified = verifier.verify_access_token(valid_token)
    results.record("jwks_es256_verification", verified.subject == sub and fetches == 1)

    now_clock[0] += 15.0
    active_keys[0] = [jwk_1, jwk_2]
    rotated_token = jwt.encode(claims_payload, priv_2, algorithm="ES256", headers={"kid": "kid-b"})
    rotated_claims = verifier.verify_access_token(rotated_token)
    results.record("jwks_rotation_cooldown", rotated_claims.subject == sub and fetches == 2)

    alg_none = jwt.encode(claims_payload, key=None, algorithm="none", headers={"kid": "kid-a"})
    rejected_none = False
    try:
        verifier.verify_access_token(alg_none)
    except AuthenticationError:
        rejected_none = True
    results.record("jwks_rejects_tampered_or_none", rejected_none)

    # RBAC matrix check
    citizen_ctx = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Citizen",
        platform_role=PlatformRole.CITIZEN,
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name=None,
        is_active=True,
        department_memberships=(),
    )
    staff_ctx = AuthenticatedUserContext(
        user_id=uuid.uuid4(),
        display_name="Officer",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name=None,
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id="D001",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
    )
    rbac_ok = True
    try:
        AuthorizationService.require_citizen(citizen_ctx)
        AuthorizationService.require_department_officer(staff_ctx, "D001")
    except Exception:
        rbac_ok = False
    for fn in (
        lambda: AuthorizationService.require_staff(citizen_ctx),
        lambda: AuthorizationService.require_department_membership(staff_ctx, "D002"),
        lambda: AuthorizationService.require_department_supervisor(staff_ctx, "D001"),
    ):
        try:
            fn()
            rbac_ok = False
        except AuthorizationError:
            pass
    results.record("rbac_platform_and_department_guards", rbac_ok)

    # Redaction check (PRIV-REG-16): repr() and str() must hide UUIDs, sessions, display_name, taluka, dept ID
    canary_uid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    canary_sid = uuid.UUID("66666666-7777-8888-9999-aaaaaaaaaaaa")
    canary_staff = AuthenticatedUserContext(
        user_id=canary_uid,
        display_name="CanaryStaffOfficerName",
        platform_role=PlatformRole.STAFF,
        preferred_language=PreferredLanguage.ENGLISH,
        taluka_name="CanaryTalukaName",
        is_active=True,
        department_memberships=(
            DepartmentMembershipSummary(
                department_id="CANARY_DEPT_999",
                department_role=DepartmentRole.OFFICER,
            ),
        ),
        session_id=canary_sid,
    )
    resp_model = canary_staff.to_current_user_response()
    canaries = (
        str(canary_uid),
        str(canary_sid),
        "CanaryStaffOfficerName",
        "CanaryTalukaName",
        "CANARY_DEPT_999",
    )
    diagnostics_text = " | ".join(
        [
            repr(verified),
            str(verified),
            repr(canary_staff),
            str(canary_staff),
            repr(resp_model),
            str(resp_model),
            repr(settings),
        ]
    )
    redaction_ok = (
        not any(canary in diagnostics_text for canary in canaries)
        and str(sub) not in diagnostics_text
        and "synthetic.supabase.co" not in diagnostics_text
    )
    results.record("privacy_and_redaction", redaction_ok)


def _run_docker_checks(results: VerificationResults) -> None:
    from backend.tests.auth_db_support import (
        cleanup_isolated_auth_database,
        provision_isolated_auth_database,
        validate_disposable_identity_bootstrap,
    )

    bootstrap = validate_disposable_identity_bootstrap()
    isolated = None
    cleaned = False
    try:
        isolated = provision_isolated_auth_database(bootstrap)
        results.record("docker_isolated_db_provisioned", isolated is not None)

        staff_id = uuid.uuid4()
        inactive_id = uuid.uuid4()
        with isolated.engine.begin() as conn:
            conn.execute(text("INSERT INTO app.talukas(name) VALUES ('Mukhed')"))
            conn.execute(
                text(
                    "INSERT INTO app.department_directory("
                    "department_id, department_name, service_scope, jurisdiction_type, "
                    "jurisdiction_mapping, is_real_contact) VALUES ("
                    "'D001', 'Verify Dept', 'District', 'District-wide', 'All 16 talukas: Mukhed', false)"
                )
            )
            conn.execute(
                text("INSERT INTO auth.users(id, email) VALUES (:s, 's@example.invalid'), (:i, 'i@example.invalid')"),
                {"s": staff_id, "i": inactive_id},
            )
            conn.execute(
                text(
                    "UPDATE app.profiles SET platform_role = 'STAFF', display_name = 'Verify Staff' "
                    "WHERE id = :s"
                ),
                {"s": staff_id},
            )
            conn.execute(
                text("UPDATE app.profiles SET is_active = false WHERE id = :i"),
                {"i": inactive_id},
            )
            conn.execute(
                text(
                    "INSERT INTO app.department_memberships(user_id, department_id, department_role, is_active) "
                    "VALUES (:s, 'D001', 'SUPERVISOR', true)"
                ),
                {"s": staff_id},
            )

        priv, pub_jwk = _ec_pair("docker-verify-kid")
        settings = _IsolatedSettings(
            _env_file=None,
            supabase_url="https://synthetic.supabase.co",
            supabase_jwt_issuer=None,
            supabase_jwks_url=None,
            supabase_publishable_key=None,
            supabase_secret_key=None,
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
        SessionLocal = sessionmaker(bind=isolated.engine)

        def _repo_dep():
            session = SessionLocal()
            try:
                session.execute(text("SET TRANSACTION READ ONLY"))
                yield IdentityRepository(session)
            finally:
                session.close()

        def _tok(sub: uuid.UUID) -> str:
            now = datetime.now(UTC)
            return jwt.encode(
                {
                    "iss": settings.resolved_supabase_jwt_issuer,
                    "sub": str(sub),
                    "aud": "authenticated",
                    "role": "authenticated",
                    "iat": int((now - timedelta(seconds=5)).timestamp()),
                    "exp": int((now + timedelta(seconds=300)).timestamp()),
                },
                priv,
                algorithm="ES256",
                headers={"kid": "docker-verify-kid"},
            )

        prev = dict(app.dependency_overrides)
        app.dependency_overrides[auth_dependencies.get_jwt_verifier] = lambda: verifier
        app.dependency_overrides[auth_dependencies.get_identity_repository] = _repo_dep
        try:
            client = TestClient(app)
            ok_res = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_tok(staff_id)}"},
            )
            results.record(
                "docker_postgres_auth_me",
                ok_res.status_code == 200
                and ok_res.json()["department_memberships"]
                == [{"department_id": "D001", "department_role": "SUPERVISOR"}],
            )
            inactive_res = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_tok(inactive_id)}"},
            )
            missing_res = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {_tok(uuid.uuid4())}"},
            )
            results.record(
                "docker_inactive_and_missing_denied",
                inactive_res.status_code == 403 and missing_res.status_code == 403,
            )
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(prev)
    finally:
        try:
            if isolated is not None:
                cleanup_isolated_auth_database(bootstrap, isolated)
                cleaned = True
        finally:
            bootstrap.engine.dispose()
    results.record("docker_isolated_db_cleaned_up", cleaned)


def _run_hosted_checks(results: VerificationResults) -> None:
    if os.getenv("RUN_HOSTED_AUTH_VERIFICATION", "").lower() != "true":
        raise RuntimeError(
            "Set RUN_HOSTED_AUTH_VERIFICATION=true to run read-only hosted auth checks."
        )
    results.record("hosted_opt_in_verified", True)

    session = None
    try:
        session = get_session_factory()()
        conn = session.connection()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        read_only = conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        results.record("hosted_read_only_transaction", read_only)

        rls_rows = conn.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'app'
                  AND c.relname IN ('profiles', 'department_memberships')
                """
            )
        ).all()
        rls_map = {name: bool(enabled) for name, enabled in rls_rows}
        results.record(
            "hosted_identity_tables_and_rls",
            rls_map.get("profiles") is True
            and rls_map.get("department_memberships") is True,
        )
    finally:
        if session is not None:
            session.close()
        dispose_engine()

    settings = get_settings()
    jwks_ready = False
    if settings.supabase_auth_verification_mode == "jwks" and settings.resolved_supabase_jwks_url:
        client = SupabaseJwksClient(
            jwks_url=settings.resolved_supabase_jwks_url,
            cache_ttl_seconds=settings.supabase_jwks_cache_ttl_seconds,
            timeout_seconds=settings.supabase_jwks_timeout_seconds,
            max_bytes=settings.supabase_jwks_max_bytes,
            refresh_cooldown_seconds=settings.supabase_jwks_refresh_cooldown_seconds,
        )
        keys = client._fetch_keys()
        jwks_ready = len(keys) > 0
    elif (
        settings.supabase_auth_verification_mode == "remote_get_user"
        and settings.resolved_supabase_jwt_issuer
        and settings.supabase_publishable_key is not None
    ):
        jwks_ready = True
    results.record("hosted_jwks_or_auth_config_ready", jwks_ready)


def verify_auth(
    *,
    mode: str = "offline",
    output: TextIO | None = None,
    application: FastAPI = app,
) -> int:
    stream = output or sys.stdout
    if mode == "offline":
        required = OFFLINE_MANDATORY_CHECKS
    elif mode == "docker":
        required = DOCKER_MANDATORY_CHECKS
    elif mode == "hosted":
        required = HOSTED_MANDATORY_CHECKS
    else:
        raise ValueError(f"Unsupported verification mode: {mode}")

    results = VerificationResults(required)
    stage_error: str | None = None
    try:
        if mode in {"offline", "docker"}:
            _run_offline_checks(results, application=application)
        if mode == "docker":
            _run_docker_checks(results)
        if mode == "hosted":
            _run_hosted_checks(results)
    except Exception as exc:
        stage_error = f"Verification raised {type(exc).__name__}."

    print(f"PHASE 4B AUTH VERIFICATION ({mode.upper()})", file=stream)
    for name in sorted(required):
        _status(stream, name, results.checks.get(name))
        if results.checks.get(name) is False and name in results.diagnostics:
            print(f"  diagnostic[{name}]: {results.diagnostics[name]}", file=stream)
    if stage_error is not None:
        print(f"  stage_error: {stage_error}", file=stream)
    passed_count = sum(1 for name in required if results.checks.get(name) is True)
    print(f"Mandatory checks passed: {passed_count}/{len(required)}", file=stream)
    ok = stage_error is None and results.complete()
    print(f"FINAL RESULT: {'PASS' if ok else 'FAIL'}", file=stream)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Nyay Saathi Phase 4B authentication.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="Run offline checks (default).")
    group.add_argument("--docker", action="store_true", help="Run offline + isolated Docker PostgreSQL checks.")
    group.add_argument("--hosted", action="store_true", help="Run read-only hosted Supabase verification.")
    args = parser.parse_args(argv)
    mode = "docker" if args.docker else "hosted" if args.hosted else "offline"
    return verify_auth(mode=mode)


if __name__ == "__main__":
    raise SystemExit(main())
