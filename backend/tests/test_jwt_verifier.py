from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import threading
import uuid

from cryptography.hazmat.primitives.asymmetric import ec, rsa
import httpx
import jwt
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
import pytest

from backend.app.core.config import Settings
from backend.app.core.exceptions import (
    AuthInfrastructureError,
    AuthenticationError,
)
from backend.app.core.security import SupabaseJwksClient, SupabaseJwtVerifier


def _ec_keypair(kid: str = "ec-kid-1"):
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = json.loads(ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return private_key, jwk_dict


def _rsa_keypair(kid: str = "rsa-kid-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, jwk_dict


def _base_claims(
    *,
    sub: str | None = None,
    issuer: str = "https://synthetic-project.supabase.co/auth/v1",
    aud: str | list[str] = "authenticated",
    role: str = "authenticated",
    offset_iat: int = -30,
    offset_exp: int = 300,
    nbf_offset: int | None = None,
    session_id: str | None = None,
    is_anonymous: bool = False,
    token_type: str | None = None,
) -> dict:
    now = datetime.now(UTC)
    payload = {
        "iss": issuer,
        "sub": sub or str(uuid.uuid4()),
        "aud": aud,
        "role": role,
        "iat": int((now + timedelta(seconds=offset_iat)).timestamp()),
        "exp": int((now + timedelta(seconds=offset_exp)).timestamp()),
        "aal": "aal1",
        "is_anonymous": is_anonymous,
        "user_metadata": {"platform_role": "ADMIN"},
        "app_metadata": {"provider": "email"},
    }
    if nbf_offset is not None:
        payload["nbf"] = int((now + timedelta(seconds=nbf_offset)).timestamp())
    if session_id is not None:
        payload["session_id"] = session_id
    if token_type is not None:
        payload["token_type"] = token_type
    return payload


def _verifier_for_jwks(
    handler,
    *,
    allowed_algorithms: list[str] | None = None,
    ttl_seconds: int = 300,
    cooldown_seconds: float = 10.0,
    max_bytes: int = 65536,
    clock=None,
) -> SupabaseJwtVerifier:
    settings = Settings(
        _env_file=None,
        supabase_url="https://synthetic-project.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_publishable_key=None,
        supabase_secret_key=None,
        supabase_auth_verification_mode="jwks",
        supabase_jwt_audience="authenticated",
        supabase_jwt_allowed_algorithms=allowed_algorithms or ["ES256", "RS256"],
        supabase_jwks_cache_ttl_seconds=max(ttl_seconds, 30),
        supabase_jwks_refresh_cooldown_seconds=max(cooldown_seconds, 1.0),
        supabase_jwks_max_bytes=max(max_bytes, 1024),
    )
    transport = httpx.MockTransport(handler)
    client = SupabaseJwksClient(
        jwks_url=settings.resolved_supabase_jwks_url,
        cache_ttl_seconds=ttl_seconds,
        timeout_seconds=settings.supabase_jwks_timeout_seconds,
        max_bytes=max_bytes,
        refresh_cooldown_seconds=cooldown_seconds,
        http_client_factory=lambda: httpx.Client(transport=transport),
        clock=clock,
    )
    return SupabaseJwtVerifier(settings=settings, jwks_client=client)


def test_valid_es256_and_rs256_tokens_verify_and_extract_claims():
    ec_priv, ec_jwk = _ec_keypair("ec-1")
    rsa_priv, rsa_jwk = _rsa_keypair("rsa-1")
    fetch_count = 0

    def handler(request):
        nonlocal fetch_count
        fetch_count += 1
        assert request.url.path == "/auth/v1/.well-known/jwks.json"
        return httpx.Response(200, json={"keys": [ec_jwk, rsa_jwk]})

    verifier = _verifier_for_jwks(handler)
    sub = uuid.uuid4()
    sid = uuid.uuid4()
    es_token = jwt.encode(
        _base_claims(sub=str(sub), session_id=str(sid), nbf_offset=-5),
        ec_priv,
        algorithm="ES256",
        headers={"kid": "ec-1", "typ": "JWT"},
    )
    rs_token = jwt.encode(
        _base_claims(sub=str(sub), session_id=str(sid)),
        rsa_priv,
        algorithm="RS256",
        headers={"kid": "rsa-1", "typ": "JWT"},
    )

    claims_ec = verifier.verify_access_token(es_token)
    claims_rs = verifier.verify_access_token(rs_token)
    assert claims_ec.subject == sub
    assert claims_ec.session_id == sid
    assert claims_ec.role == "authenticated"
    assert claims_rs.subject == sub
    assert fetch_count == 1  # Cached across repeated requests


def test_jwks_cache_ttl_expiry_and_rotation_and_cooldown():
    priv_1, jwk_1 = _ec_keypair("kid-1")
    priv_2, jwk_2 = _ec_keypair("kid-2")
    now = [100.0]
    current_keys = [[jwk_1]]
    fetch_count = 0

    def handler(_request):
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, json={"keys": list(current_keys[0])})

    verifier = _verifier_for_jwks(
        handler,
        ttl_seconds=300,
        cooldown_seconds=10.0,
        clock=lambda: now[0],
    )

    t1 = jwt.encode(_base_claims(), priv_1, algorithm="ES256", headers={"kid": "kid-1"})
    verifier.verify_access_token(t1)
    assert fetch_count == 1

    # Unknown kid spam inside cooldown does not hammer JWKS endpoint
    t_unknown = jwt.encode(_base_claims(), priv_2, algorithm="ES256", headers={"kid": "unknown-kid"})
    verifier.verify_access_token  # verify callable
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(t_unknown)
    assert fetch_count == 2  # One unscheduled rotation check allowed

    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(t_unknown)
    assert fetch_count == 2  # Suppressed by cooldown

    # Advance past cooldown and publish rotated key kid-2
    now[0] += 11.0
    current_keys[0] = [jwk_1, jwk_2]
    t2 = jwt.encode(_base_claims(), priv_2, algorithm="ES256", headers={"kid": "kid-2"})
    claims2 = verifier.verify_access_token(t2)
    assert claims2.role == "authenticated"
    assert fetch_count == 3

    # Advance past TTL -> refreshes cleanly
    now[0] += 305.0
    verifier.verify_access_token(t2)
    assert fetch_count == 4


def test_single_flight_concurrent_jwks_refresh():
    priv, jwk_1 = _ec_keypair("kid-sync")
    fetch_count = 0
    gate = threading.Event()

    def handler(_request):
        nonlocal fetch_count
        fetch_count += 1
        gate.wait(timeout=1.0)
        return httpx.Response(200, json={"keys": [jwk_1]})

    verifier = _verifier_for_jwks(handler)
    token = jwt.encode(_base_claims(), priv, algorithm="ES256", headers={"kid": "kid-sync"})
    gate.set()
    errors = []

    def worker():
        try:
            verifier.verify_access_token(token)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert fetch_count == 1


@pytest.mark.parametrize(
    "claim_overrides",
    [
        {"offset_exp": -600},  # expired past leeway
        {"nbf_offset": 600},  # not valid yet
        {"offset_iat": 600},  # issued far in future
        {"issuer": "https://evil.example/auth/v1"},
        {"aud": "other-audience"},
        {"role": "anon"},
        {"role": "service_role"},
        {"role": ""},
        {"sub": "not-a-uuid"},
        {"session_id": "invalid-session-uuid"},
        {"is_anonymous": True},
        {"token_type": "refresh"},
    ],
)
def test_invalid_claims_are_rejected_with_401_error(claim_overrides):
    priv, jwk_1 = _ec_keypair("kid-1")
    verifier = _verifier_for_jwks(lambda _r: httpx.Response(200, json={"keys": [jwk_1]}))
    claims = _base_claims(**claim_overrides)
    token = jwt.encode(claims, priv, algorithm="ES256", headers={"kid": "kid-1"})
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(token)


def test_algorithm_confusion_alg_none_and_bad_signature_rejected():
    priv, jwk_1 = _ec_keypair("kid-1")
    other_priv, _ = _ec_keypair("kid-1")
    verifier = _verifier_for_jwks(lambda _r: httpx.Response(200, json={"keys": [jwk_1]}))

    # Wrong private key signature
    bad_sig = jwt.encode(_base_claims(), other_priv, algorithm="ES256", headers={"kid": "kid-1"})
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(bad_sig)

    # alg=none
    alg_none = jwt.encode(_base_claims(), key=None, algorithm="none", headers={"kid": "kid-1"})
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(alg_none)

    # Symmetric HS256 using public JWK material as HMAC secret (algorithm confusion)
    def _b64u(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    hs_header = _b64u(json.dumps({"alg": "HS256", "kid": "kid-1", "typ": "JWT"}).encode())
    hs_payload = _b64u(json.dumps(_base_claims()).encode())
    hs_signing_input = f"{hs_header}.{hs_payload}".encode("ascii")
    hs_sig = _b64u(hmac.new(json.dumps(jwk_1).encode("utf-8"), hs_signing_input, hashlib.sha256).digest())
    hs_token = f"{hs_header}.{hs_payload}.{hs_sig}"
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(hs_token)

    # Algorithm mismatch against JWK key type (RSA claim against EC JWK)
    rsa_priv, _ = _rsa_keypair("kid-1")
    rsa_on_ec_kid = jwt.encode(_base_claims(), rsa_priv, algorithm="RS256", headers={"kid": "kid-1"})
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(rsa_on_ec_kid)

    # Missing kid
    no_kid = jwt.encode(_base_claims(), priv, algorithm="ES256")
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(no_kid)

    # Missing required claims
    no_sub = _base_claims()
    del no_sub["sub"]
    no_sub_token = jwt.encode(no_sub, priv, algorithm="ES256", headers={"kid": "kid-1"})
    with pytest.raises(AuthenticationError):
        verifier.verify_access_token(no_sub_token)


def test_jwks_infrastructure_failures_raise_503_error():
    from scripts.verify_auth import build_unconfigured_auth_settings

    # Unconfigured settings
    unconfigured = SupabaseJwtVerifier(settings=build_unconfigured_auth_settings())
    priv, jwk_1 = _ec_keypair("kid-1")
    token = jwt.encode(_base_claims(), priv, algorithm="ES256", headers={"kid": "kid-1"})
    with pytest.raises(AuthInfrastructureError):
        unconfigured.verify_access_token(token)

    # Empty JWKS (legacy symmetric project mismatch)
    empty_verifier = _verifier_for_jwks(lambda _r: httpx.Response(200, json={"keys": []}))
    with pytest.raises(AuthInfrastructureError):
        empty_verifier.verify_access_token(token)

    # Duplicate kid ambiguity
    dup_verifier = _verifier_for_jwks(
        lambda _r: httpx.Response(200, json={"keys": [jwk_1, dict(jwk_1)]})
    )
    with pytest.raises(AuthInfrastructureError):
        dup_verifier.verify_access_token(token)

    # Upstream 500 error
    down_verifier = _verifier_for_jwks(lambda _r: httpx.Response(500))
    with pytest.raises(AuthInfrastructureError):
        down_verifier.verify_access_token(token)

    # Oversized JWKS payload
    big_verifier = _verifier_for_jwks(
        lambda _r: httpx.Response(200, content=b"{" + b" " * 2048 + b"}"),
        max_bytes=1024,
    )
    with pytest.raises(AuthInfrastructureError):
        big_verifier.verify_access_token(token)


def test_explicit_remote_get_user_mode():
    sub = uuid.uuid4()
    settings = Settings(
        _env_file=None,
        supabase_url="https://legacy-project.supabase.co",
        supabase_jwt_issuer=None,
        supabase_jwks_url=None,
        supabase_jwt_audience="authenticated",
        supabase_publishable_key="sb_publishable_placeholder",
        supabase_auth_verification_mode="remote_get_user",
    )
    token = jwt.encode(
        _base_claims(sub=str(sub)),
        "synthetic-legacy-hmac-secret-at-least-32-bytes",
        algorithm="HS256",
    )

    def ok_handler(request):
        assert request.url.path == "/auth/v1/user"
        assert request.headers["apikey"] == "sb_publishable_placeholder"
        return httpx.Response(
            200,
            json={
                "id": str(sub),
                "aud": "authenticated",
                "role": "authenticated",
                "is_anonymous": False,
            },
        )

    verifier = SupabaseJwtVerifier(
        settings=settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(ok_handler),
            follow_redirects=False,
        ),
    )
    claims = verifier.verify_access_token(token)
    assert claims.subject == sub
    assert claims.verification_method == "remote_get_user"

    # Rejects 401 from /auth/v1/user as AuthenticationError
    invalid_verifier = SupabaseJwtVerifier(
        settings=settings,
        http_client_factory=lambda: httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(401)),
            follow_redirects=False,
        ),
    )
    with pytest.raises(AuthenticationError):
        invalid_verifier.verify_access_token(token)
