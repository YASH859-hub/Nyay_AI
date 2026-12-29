"""Short-lived server-signed JWT authentication and CallerScope enforcement (FIX-03).

Never trusts unsigned raw headers or client-supplied authorization claims.
Rejects missing, malformed, expired, bad-signature, wrong-issuer, wrong-audience,
oversized-lifetime, or invalid-agent tokens with ``ScopeDeniedError`` / ``AuthError``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_ISSUER = "nyay-saathi-fastapi"
DEFAULT_AUDIENCE = "nyay-saathi-mcp"
DEFAULT_TTL_SECONDS = 300
MAX_TTL_SECONDS = 900
CLOCK_SKEW_SECONDS = 30

ALLOWED_ROLES = frozenset({"CITIZEN", "OFFICER", "SUPERVISOR", "SYSTEM_AGENT"})
APPROVED_AGENT_IDS = frozenset({"A01", "A02", "A03", "A04", "A05", "A06"})
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class ScopeDeniedError(PermissionError):
    """Raised when an authenticated or unauthenticated caller lacks permission."""

    def __init__(
        self,
        message: str = "Caller is not authorized to access this resource.",
        *,
        error_code: str = "SCOPE_DENIED",
        http_status: int = 403,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status


@dataclass(frozen=True)
class CallerScope:
    """Verified server-side scope extracted strictly from a signed JWT."""

    caller_id: str
    role: str
    agent_id: str | None
    allowed_departments: frozenset[str] | None
    allowed_talukas: frozenset[str] | None
    include_sensitive: bool
    case_id: str | None
    trace_id: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + padding).encode("ascii"))


def _validate_secret(secret: str) -> bytes:
    if not isinstance(secret, str) or len(secret.strip()) < 16:
        raise ValueError("MCP signing secret must be at least 16 characters.")
    return secret.encode("utf-8")


def _is_clean_token(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not _CONTROL_RE.search(value)


def mint_caller_scope_jwt(
    scope: CallerScope,
    *,
    secret: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    issuer: str = DEFAULT_ISSUER,
    audience: str = DEFAULT_AUDIENCE,
    now_epoch: int | None = None,
) -> str:
    """Mint a short-lived HS256 JWT encoding verified ``CallerScope`` claims."""
    if scope.role not in ALLOWED_ROLES:
        raise ValueError(f"Unsupported role: {scope.role!r}")
    if scope.agent_id is not None and scope.agent_id not in APPROVED_AGENT_IDS:
        raise ValueError(f"Unsupported agent_id: {scope.agent_id!r}")
    if scope.role == "SYSTEM_AGENT" and scope.agent_id not in APPROVED_AGENT_IDS:
        raise ValueError("SYSTEM_AGENT requires a valid approved agent_id.")
    if isinstance(ttl_seconds, bool) or not (1 <= ttl_seconds <= MAX_TTL_SECONDS):
        raise ValueError(f"ttl_seconds must be between 1 and {MAX_TTL_SECONDS}.")

    key = _validate_secret(secret)
    iat = int(time.time()) if now_epoch is None else int(now_epoch)
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "iat": iat,
        "exp": iat + ttl_seconds,
        "sub": scope.caller_id,
        "role": scope.role,
        "agent_id": scope.agent_id,
        "allowed_departments": (
            sorted(scope.allowed_departments) if scope.allowed_departments is not None else None
        ),
        "allowed_talukas": (
            sorted(scope.allowed_talukas) if scope.allowed_talukas is not None else None
        ),
        "include_sensitive": bool(scope.include_sensitive),
        "case_id": scope.case_id,
        "trace_id": scope.trace_id,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(key, signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_caller_scope_jwt(
    token: str | None,
    *,
    secret: str,
    issuer: str = DEFAULT_ISSUER,
    audience: str = DEFAULT_AUDIENCE,
    now_epoch: int | None = None,
) -> CallerScope:
    """Verify HS256 JWT signature, iat/exp/lifetime, issuer, audience, and scope claims."""
    if not isinstance(token, str) or not token.strip():
        raise ScopeDeniedError("Missing caller scope token.", error_code="SCOPE_DENIED", http_status=401)

    raw = token.strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()

    parts = raw.split(".")
    if len(parts) != 3 or not all(parts):
        raise ScopeDeniedError("Malformed caller scope token.", error_code="SCOPE_DENIED", http_status=401)

    h_b64, p_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        provided_sig = _b64url_decode(s_b64)
    except Exception:
        raise ScopeDeniedError("Invalid caller scope token encoding.", error_code="SCOPE_DENIED", http_status=401) from None

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ScopeDeniedError("Unsupported token algorithm.", error_code="SCOPE_DENIED", http_status=401)
    if not isinstance(payload, dict):
        raise ScopeDeniedError("Invalid token payload.", error_code="SCOPE_DENIED", http_status=401)

    key = _validate_secret(secret)
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(key, signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ScopeDeniedError("Invalid caller scope token signature.", error_code="SCOPE_DENIED", http_status=401)

    now = int(time.time()) if now_epoch is None else int(now_epoch)
    iat = payload.get("iat")
    exp = payload.get("exp")
    if isinstance(iat, bool) or not isinstance(iat, (int, float)):
        raise ScopeDeniedError("Missing or invalid iat claim.", error_code="SCOPE_DENIED", http_status=401)
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp <= now:
        raise ScopeDeniedError("Caller scope token has expired.", error_code="SCOPE_DENIED", http_status=401)
    if iat > now + CLOCK_SKEW_SECONDS:
        raise ScopeDeniedError("Caller scope token issued in the future.", error_code="SCOPE_DENIED", http_status=401)
    if exp - iat <= 0 or exp - iat > MAX_TTL_SECONDS:
        raise ScopeDeniedError("Caller scope token lifetime exceeds limit.", error_code="SCOPE_DENIED", http_status=401)
    if payload.get("iss") != issuer or payload.get("aud") != audience:
        raise ScopeDeniedError("Caller scope token issuer or audience mismatch.", error_code="SCOPE_DENIED", http_status=401)

    caller_id = payload.get("sub")
    role = payload.get("role")
    trace_id = payload.get("trace_id")
    if not _is_clean_token(caller_id):
        raise ScopeDeniedError("Missing caller_id claim.", error_code="SCOPE_DENIED", http_status=401)
    if role not in ALLOWED_ROLES:
        raise ScopeDeniedError("Invalid caller role claim.", error_code="SCOPE_DENIED", http_status=403)
    if not _is_clean_token(trace_id):
        raise ScopeDeniedError("Missing trace_id claim.", error_code="SCOPE_DENIED", http_status=401)

    agent_id = payload.get("agent_id")
    if agent_id is not None and agent_id not in APPROVED_AGENT_IDS:
        raise ScopeDeniedError("Unknown agent_id claim.", error_code="SCOPE_DENIED", http_status=403)
    if role == "SYSTEM_AGENT" and agent_id is None:
        raise ScopeDeniedError("SYSTEM_AGENT requires an approved agent_id.", error_code="SCOPE_DENIED", http_status=403)

    def _parse_allowlist(claim_name: str) -> frozenset[str] | None:
        raw_list = payload.get(claim_name)
        if raw_list is None:
            return None
        if not isinstance(raw_list, list) or not all(_is_clean_token(v) for v in raw_list):
            raise ScopeDeniedError(f"Invalid {claim_name} claim.", error_code="SCOPE_DENIED", http_status=403)
        return frozenset(v.strip() for v in raw_list)

    include_sensitive = payload.get("include_sensitive", False)
    if type(include_sensitive) is not bool:
        raise ScopeDeniedError("Invalid include_sensitive claim.", error_code="SCOPE_DENIED", http_status=403)

    case_id = payload.get("case_id")
    if case_id is not None and not _is_clean_token(case_id):
        raise ScopeDeniedError("Invalid case_id claim.", error_code="SCOPE_DENIED", http_status=403)

    return CallerScope(
        caller_id=caller_id.strip(),
        role=role,
        agent_id=agent_id,
        allowed_departments=_parse_allowlist("allowed_departments"),
        allowed_talukas=_parse_allowlist("allowed_talukas"),
        include_sensitive=include_sensitive,
        case_id=case_id.strip() if isinstance(case_id, str) else None,
        trace_id=trace_id.strip(),
    )
