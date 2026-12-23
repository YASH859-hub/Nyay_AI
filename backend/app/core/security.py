from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import threading
import time
from typing import Any
from uuid import UUID

import httpx
import jwt
from jwt import PyJWK
from jwt.exceptions import PyJWKError, PyJWTError

from ..core.config import Settings, get_settings
from ..core.exceptions import (
    AuthInfrastructureError,
    AuthenticationError,
)
from ..schemas.auth import VerifiedTokenClaims

_MAX_BEARER_TOKEN_LENGTH = 16384
_ALLOWED_TOKEN_TYPES = frozenset({"JWT", "AT+JWT"})
_ALGORITHM_KEY_RULES: dict[str, tuple[str, str | None]] = {
    "ES256": ("EC", "P-256"),
    "ES384": ("EC", "P-384"),
    "ES512": ("EC", "P-521"),
    "RS256": ("RSA", None),
    "RS384": ("RSA", None),
    "RS512": ("RSA", None),
    "PS256": ("RSA", None),
    "EdDSA": ("OKP", "Ed25519"),
}
_FORBIDDEN_JWT_ROLES = frozenset({"anon", "service_role", "supabase_admin"})


@dataclass(frozen=True, slots=True)
class _CachedJwkEntry:
    kid: str
    kty: str
    crv: str | None
    alg: str | None
    pyjwk: PyJWK


def _validate_compact_token_shape(token: str) -> str:
    if not isinstance(token, str):
        raise AuthenticationError("Authentication credentials are missing or invalid.")
    if not token or token.strip() != token:
        raise AuthenticationError("Authentication credentials are missing or invalid.")
    if len(token) > _MAX_BEARER_TOKEN_LENGTH or any(ch.isspace() for ch in token):
        raise AuthenticationError("Authentication credentials are missing or invalid.")
    parts = token.split(".")
    if len(parts) != 3 or any(not part for part in parts):
        raise AuthenticationError("Authentication credentials are invalid.")
    return token


def _inspect_unverified_header(
    token: str,
    *,
    allowed_algorithms: list[str],
    require_kid: bool,
) -> tuple[str, str | None]:
    try:
        header = jwt.get_unverified_header(token)
    except PyJWTError as exc:
        raise AuthenticationError("Authentication token header is invalid.") from exc

    if not isinstance(header, dict):
        raise AuthenticationError("Authentication token header is invalid.")

    typ = header.get("typ")
    if typ is not None:
        if not isinstance(typ, str) or typ.strip().upper() not in _ALLOWED_TOKEN_TYPES:
            raise AuthenticationError("Unsupported authentication token type.")

    alg = header.get("alg")
    if not isinstance(alg, str) or not alg.strip():
        raise AuthenticationError("Authentication token algorithm is invalid.")
    alg_clean = alg.strip()
    if alg_clean.casefold() == "none" or alg_clean.upper().startswith("HS"):
        raise AuthenticationError("Unsupported authentication token algorithm.")
    if alg_clean not in allowed_algorithms:
        raise AuthenticationError("Unsupported authentication token algorithm.")

    kid = header.get("kid")
    if require_kid:
        if not isinstance(kid, str) or not kid.strip() or len(kid) > 256:
            raise AuthenticationError("Authentication token key identifier is missing.")
        return alg_clean, kid.strip()
    if kid is not None and (not isinstance(kid, str) or not kid.strip()):
        raise AuthenticationError("Authentication token key identifier is invalid.")
    return alg_clean, kid.strip() if isinstance(kid, str) else None


def _parse_jwk_entry(raw_key: Any) -> _CachedJwkEntry | None:
    if not isinstance(raw_key, dict):
        raise AuthInfrastructureError("JWKS contains an invalid key entry.")
    kid = raw_key.get("kid")
    if not isinstance(kid, str) or not kid.strip():
        raise AuthInfrastructureError("JWKS key entry is missing a valid kid.")
    kid_clean = kid.strip()

    use = raw_key.get("use")
    if use is not None and use != "sig":
        return None
    key_ops = raw_key.get("key_ops")
    if key_ops is not None:
        if not isinstance(key_ops, list) or "verify" not in key_ops:
            return None

    kty = raw_key.get("kty")
    if not isinstance(kty, str) or not kty.strip():
        raise AuthInfrastructureError("JWKS key entry is missing a key type.")
    crv = raw_key.get("crv")
    if crv is not None and not isinstance(crv, str):
        raise AuthInfrastructureError("JWKS key entry has an invalid curve.")
    jwk_alg = raw_key.get("alg")
    if jwk_alg is not None and not isinstance(jwk_alg, str):
        raise AuthInfrastructureError("JWKS key entry has an invalid algorithm.")

    try:
        parsed_jwk = PyJWK.from_dict(raw_key)
    except PyJWKError as exc:
        raise AuthInfrastructureError("JWKS key entry could not be loaded.") from exc

    return _CachedJwkEntry(
        kid=kid_clean,
        kty=kty.strip(),
        crv=crv.strip() if isinstance(crv, str) else None,
        alg=jwk_alg.strip() if isinstance(jwk_alg, str) else None,
        pyjwk=parsed_jwk,
    )


def _assert_key_matches_algorithm(entry: _CachedJwkEntry, alg: str) -> None:
    expected = _ALGORITHM_KEY_RULES.get(alg)
    if expected is None:
        raise AuthenticationError("Unsupported authentication token algorithm.")
    expected_kty, expected_crv = expected
    if entry.kty != expected_kty:
        raise AuthenticationError("Signing key type does not match token algorithm.")
    if expected_crv is not None and entry.crv != expected_crv:
        raise AuthenticationError("Signing key curve does not match token algorithm.")
    if entry.alg is not None and entry.alg != alg:
        raise AuthenticationError("Signing key algorithm does not match token header.")


def _read_bounded_json(
    response: httpx.Response,
    *,
    max_bytes: int,
    error_message: str,
) -> Any:
    if response.status_code != 200:
        raise AuthInfrastructureError(error_message)
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise AuthInfrastructureError(error_message) from exc
        if declared_length > max_bytes:
            raise AuthInfrastructureError(error_message)

    raw_chunks = bytearray()
    for chunk in response.iter_bytes():
        raw_chunks.extend(chunk)
        if len(raw_chunks) > max_bytes:
            raise AuthInfrastructureError(error_message)
    try:
        return json.loads(raw_chunks.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthInfrastructureError(error_message) from exc


class SupabaseJwksClient:
    """Thread-safe bounded cache and fetcher for Supabase Auth asymmetric JWKS."""

    def __init__(
        self,
        *,
        jwks_url: str,
        cache_ttl_seconds: int = 300,
        timeout_seconds: float = 5.0,
        max_bytes: int = 65536,
        refresh_cooldown_seconds: float = 10.0,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._jwks_url = jwks_url
        self._cache_ttl_seconds = cache_ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._max_bytes = max_bytes
        self._refresh_cooldown_seconds = refresh_cooldown_seconds
        self._http_client_factory = http_client_factory or self._default_http_client
        self._clock = clock or time.monotonic
        self._state_lock = threading.RLock()
        self._fetch_lock = threading.Lock()
        self._keys_by_kid: dict[str, _CachedJwkEntry] = {}
        self._fetched_at: float | None = None
        self._last_unscheduled_refresh_at: float | None = None

    def _default_http_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout_seconds,
            follow_redirects=False,
        )

    def _is_cache_fresh(self, now: float) -> bool:
        return (
            self._fetched_at is not None
            and (now - self._fetched_at) < self._cache_ttl_seconds
        )

    def _fetch_keys(self) -> dict[str, _CachedJwkEntry]:
        try:
            with self._http_client_factory() as client:
                with client.stream(
                    "GET",
                    self._jwks_url,
                    headers={"Accept": "application/json"},
                ) as response:
                    payload = _read_bounded_json(
                        response,
                        max_bytes=self._max_bytes,
                        error_message="Authentication signing keys are unavailable.",
                    )
        except AuthInfrastructureError:
            raise
        except httpx.HTTPError as exc:
            raise AuthInfrastructureError(
                "Authentication signing keys are unavailable."
            ) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise AuthInfrastructureError("Authentication JWKS payload is invalid.")
        raw_keys = payload["keys"]
        if not raw_keys:
            raise AuthInfrastructureError(
                "Authentication JWKS contains no asymmetric signing keys."
            )

        parsed_keys: dict[str, _CachedJwkEntry] = {}
        seen_kids: set[str] = set()
        for raw_key in raw_keys:
            if not isinstance(raw_key, dict):
                raise AuthInfrastructureError("Authentication JWKS payload is invalid.")
            raw_kid = raw_key.get("kid")
            if not isinstance(raw_kid, str) or not raw_kid.strip():
                raise AuthInfrastructureError("Authentication JWKS payload is invalid.")
            kid_clean = raw_kid.strip()
            if kid_clean in seen_kids:
                raise AuthInfrastructureError(
                    "Authentication JWKS contains ambiguous signing key identifiers."
                )
            seen_kids.add(kid_clean)
            entry = _parse_jwk_entry(raw_key)
            if entry is not None:
                parsed_keys[entry.kid] = entry

        if not parsed_keys:
            raise AuthInfrastructureError(
                "Authentication JWKS contains no usable signing keys."
            )
        return parsed_keys

    def get_signing_key(self, *, kid: str, alg: str) -> PyJWK:
        now = self._clock()
        with self._state_lock:
            if self._is_cache_fresh(now):
                entry = self._keys_by_kid.get(kid)
                if entry is not None:
                    _assert_key_matches_algorithm(entry, alg)
                    return entry.pyjwk
                if (
                    self._last_unscheduled_refresh_at is not None
                    and (now - self._last_unscheduled_refresh_at)
                    < self._refresh_cooldown_seconds
                ):
                    raise AuthenticationError("Authentication token signing key is unknown.")

        with self._fetch_lock:
            now = self._clock()
            with self._state_lock:
                cache_fresh = self._is_cache_fresh(now)
                if cache_fresh:
                    entry = self._keys_by_kid.get(kid)
                    if entry is not None:
                        _assert_key_matches_algorithm(entry, alg)
                        return entry.pyjwk
                    if (
                        self._last_unscheduled_refresh_at is not None
                        and (now - self._last_unscheduled_refresh_at)
                        < self._refresh_cooldown_seconds
                    ):
                        raise AuthenticationError(
                            "Authentication token signing key is unknown."
                        )
                    self._last_unscheduled_refresh_at = now

            keys = self._fetch_keys()
            refreshed_at = self._clock()
            with self._state_lock:
                self._keys_by_kid = keys
                self._fetched_at = refreshed_at
                entry = self._keys_by_kid.get(kid)

        if entry is None:
            raise AuthenticationError("Authentication token signing key is unknown.")
        _assert_key_matches_algorithm(entry, alg)
        return entry.pyjwk

    def invalidate(self) -> None:
        with self._state_lock:
            self._keys_by_kid = {}
            self._fetched_at = None
            self._last_unscheduled_refresh_at = None


def _parse_uuid_claim(value: Any, *, field_name: str) -> UUID:
    if not isinstance(value, str) or not value.strip():
        raise AuthenticationError(f"Authentication token {field_name} claim is invalid.")
    try:
        return UUID(value.strip())
    except ValueError as exc:
        raise AuthenticationError(
            f"Authentication token {field_name} claim is invalid."
        ) from exc


def _parse_timestamp_claim(value: Any, *, field_name: str) -> datetime:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AuthenticationError(f"Authentication token {field_name} claim is invalid.")
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise AuthenticationError(
            f"Authentication token {field_name} claim is invalid."
        ) from exc


class SupabaseJwtVerifier:
    """Strict verifier for Supabase Auth user access tokens."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        jwks_client: SupabaseJwksClient | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._http_client_factory = http_client_factory
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._jwks_client = jwks_client

    def _get_jwks_client(self) -> SupabaseJwksClient:
        if self._jwks_client is not None:
            return self._jwks_client
        jwks_url = self._settings.resolved_supabase_jwks_url
        if not jwks_url:
            raise AuthInfrastructureError("Authentication service is not configured.")
        self._jwks_client = SupabaseJwksClient(
            jwks_url=jwks_url,
            cache_ttl_seconds=self._settings.supabase_jwks_cache_ttl_seconds,
            timeout_seconds=self._settings.supabase_jwks_timeout_seconds,
            max_bytes=self._settings.supabase_jwks_max_bytes,
            refresh_cooldown_seconds=self._settings.supabase_jwks_refresh_cooldown_seconds,
            http_client_factory=self._http_client_factory,
        )
        return self._jwks_client

    def verify_access_token(self, token: str) -> VerifiedTokenClaims:
        compact_token = _validate_compact_token_shape(token)
        mode = self._settings.supabase_auth_verification_mode
        if mode == "jwks":
            return self._verify_with_jwks(compact_token)
        if mode == "remote_get_user":
            return self._verify_with_remote_get_user(compact_token)
        raise AuthInfrastructureError("Authentication verification mode is invalid.")

    def _verify_with_jwks(self, token: str) -> VerifiedTokenClaims:
        issuer = self._settings.resolved_supabase_jwt_issuer
        jwks_url = self._settings.resolved_supabase_jwks_url
        if not issuer or not jwks_url:
            raise AuthInfrastructureError("Authentication service is not configured.")

        alg, kid = _inspect_unverified_header(
            token,
            allowed_algorithms=self._settings.supabase_jwt_allowed_algorithms,
            require_kid=True,
        )
        assert kid is not None
        signing_key = self._get_jwks_client().get_signing_key(kid=kid, alg=alg)

        now = self._wall_clock()
        try:
            claims = jwt.decode(
                token,
                key=signing_key.key,
                algorithms=[alg],
                audience=self._settings.supabase_jwt_audience,
                issuer=issuer,
                leeway=timedelta(seconds=self._settings.supabase_jwt_leeway_seconds),
                options={
                    "require": ["exp", "iat", "iss", "aud", "sub"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except PyJWTError as exc:
            raise AuthenticationError("Authentication token is invalid or expired.") from exc

        return self._validate_claims(claims, expected_issuer=issuer, now=now)

    def _validate_claims(
        self,
        claims: Any,
        *,
        expected_issuer: str,
        now: datetime,
    ) -> VerifiedTokenClaims:
        if not isinstance(claims, dict):
            raise AuthenticationError("Authentication token claims are invalid.")

        token_type = claims.get("token_type")
        if token_type is not None and str(token_type).casefold() == "refresh":
            raise AuthenticationError("Refresh tokens cannot authenticate API requests.")

        if bool(claims.get("is_anonymous")) is True:
            raise AuthenticationError("Anonymous sessions are not permitted.")

        role = claims.get("role")
        if not isinstance(role, str) or role in _FORBIDDEN_JWT_ROLES or role != "authenticated":
            raise AuthenticationError("Authenticated user role claim is required.")

        subject = _parse_uuid_claim(claims.get("sub"), field_name="sub")

        issuer = claims.get("iss")
        if issuer != expected_issuer:
            raise AuthenticationError("Authentication token issuer is invalid.")

        raw_aud = claims.get("aud")
        expected_aud = self._settings.supabase_jwt_audience
        if isinstance(raw_aud, list):
            if expected_aud not in raw_aud:
                raise AuthenticationError("Authentication token audience is invalid.")
            audience = expected_aud
        elif isinstance(raw_aud, str) and raw_aud == expected_aud:
            audience = raw_aud
        else:
            raise AuthenticationError("Authentication token audience is invalid.")

        issued_at = _parse_timestamp_claim(claims.get("iat"), field_name="iat")
        expires_at = _parse_timestamp_claim(claims.get("exp"), field_name="exp")
        max_future_skew = timedelta(
            seconds=self._settings.supabase_jwt_max_iat_future_skew_seconds
        )
        if issued_at > now + max_future_skew:
            raise AuthenticationError("Authentication token issue time is in the future.")
        if expires_at <= issued_at:
            raise AuthenticationError("Authentication token lifetime is invalid.")

        not_before: datetime | None = None
        if "nbf" in claims and claims["nbf"] is not None:
            not_before = _parse_timestamp_claim(claims["nbf"], field_name="nbf")

        session_id: UUID | None = None
        if "session_id" in claims and claims["session_id"] is not None:
            session_id = _parse_uuid_claim(claims["session_id"], field_name="session_id")

        aal: str | None = None
        if "aal" in claims and claims["aal"] is not None:
            if not isinstance(claims["aal"], str) or not claims["aal"].strip():
                raise AuthenticationError("Authentication assurance level is invalid.")
            aal = claims["aal"].strip()

        return VerifiedTokenClaims(
            subject=subject,
            issuer=issuer,
            audience=audience,
            role="authenticated",
            issued_at=issued_at,
            expires_at=expires_at,
            not_before=not_before,
            session_id=session_id,
            aal=aal,
            verification_method="jwks",
        )

    def _verify_with_remote_get_user(self, token: str) -> VerifiedTokenClaims:
        issuer = self._settings.resolved_supabase_jwt_issuer
        publishable_key = self._settings.supabase_publishable_key
        if not issuer or publishable_key is None:
            raise AuthInfrastructureError("Authentication service is not configured.")

        try:
            header = jwt.get_unverified_header(token)
        except PyJWTError as exc:
            raise AuthenticationError("Authentication token header is invalid.") from exc
        if not isinstance(header, dict):
            raise AuthenticationError("Authentication token header is invalid.")
        alg = header.get("alg")
        if not isinstance(alg, str) or alg.strip().casefold() == "none":
            raise AuthenticationError("Unsupported authentication token algorithm.")

        user_url = f"{issuer}/user"
        factory = self._http_client_factory or (
            lambda: httpx.Client(
                timeout=self._settings.supabase_jwks_timeout_seconds,
                follow_redirects=False,
            )
        )
        try:
            with factory() as client:
                with client.stream(
                    "GET",
                    user_url,
                    headers={
                        "apikey": publishable_key.get_secret_value(),
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                ) as response:
                    if response.status_code in {401, 403}:
                        raise AuthenticationError(
                            "Authentication token is invalid or expired."
                        )
                    payload = _read_bounded_json(
                        response,
                        max_bytes=self._settings.supabase_jwks_max_bytes,
                        error_message="Authentication verification service is unavailable.",
                    )
        except AuthenticationError:
            raise
        except AuthInfrastructureError:
            raise
        except httpx.HTTPError as exc:
            raise AuthInfrastructureError(
                "Authentication verification service is unavailable."
            ) from exc

        if not isinstance(payload, dict):
            raise AuthInfrastructureError(
                "Authentication verification service returned invalid data."
            )
        if bool(payload.get("is_anonymous")) is True:
            raise AuthenticationError("Anonymous sessions are not permitted.")
        if payload.get("role") != "authenticated":
            raise AuthenticationError("Authenticated user role is required.")
        if payload.get("aud") != self._settings.supabase_jwt_audience:
            raise AuthenticationError("Authentication token audience is invalid.")

        subject = _parse_uuid_claim(payload.get("id"), field_name="id")
        now = self._wall_clock()
        return VerifiedTokenClaims(
            subject=subject,
            issuer=issuer,
            audience=self._settings.supabase_jwt_audience,
            role="authenticated",
            issued_at=now,
            expires_at=now,
            verification_method="remote_get_user",
        )


def create_jwt_verifier(settings: Settings | None = None) -> SupabaseJwtVerifier:
    return SupabaseJwtVerifier(settings=settings or get_settings())
