"""Short-lived server-signed JWT authentication and CallerScope enforcement (D13).

Never trusts unsigned raw headers or client-supplied authorization claims.
Rejects missing, malformed, expired, bad-signature, wrong-issuer, or wrong-audience
tokens with ``ScopeDeniedError`` (code: ``SCOPE_DENIED``).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_ISSUER = "nyay-saathi-fastapi"
DEFAULT_AUDIENCE = "nyay-saathi-mcp"
DEFAULT_TTL_SECONDS = 300
MAX_TTL_SECONDS = 900

ALLOWED_ROLES = frozenset({"CITIZEN", "OFFICER", "SUPERVISOR", "SYSTEM_AGENT"})


class ScopeDeniedError(PermissionError):
    """Raised when a caller token or scope check fails."""

    def __init__(self, message: str = "Caller is not authorized to access this resource.") -> None:
        super().__init__(message)
        self.error_code = "SCOPE_DENIED"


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
    """Verify HS256 JWT signature, expiry, issuer, audience, and scope claims."""
    if not isinstance(token, str) or not token.strip():
        raise ScopeDeniedError("Missing caller scope token.")

    raw = token.strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()

    parts = raw.split(".")
    if len(parts) != 3 or not all(parts):
        raise ScopeDeniedError("Malformed caller scope token.")

    h_b64, p_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        provided_sig = _b64url_decode(s_b64)
    except Exception:
        raise ScopeDeniedError("Invalid caller scope token encoding.") from None

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise ScopeDeniedError("Unsupported token algorithm.")
    if not isinstance(payload, dict):
        raise ScopeDeniedError("Invalid token payload.")

    key = _validate_secret(secret)
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(key, signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ScopeDeniedError("Invalid caller scope token signature.")

    now = int(time.time()) if now_epoch is None else int(now_epoch)
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp <= now:
        raise ScopeDeniedError("Caller scope token has expired.")
    if payload.get("iss") != issuer or payload.get("aud") != audience:
        raise ScopeDeniedError("Caller scope token issuer or audience mismatch.")

    caller_id = payload.get("sub")
    role = payload.get("role")
    trace_id = payload.get("trace_id")
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ScopeDeniedError("Missing caller_id claim.")
    if role not in ALLOWED_ROLES:
        raise ScopeDeniedError("Invalid caller role claim.")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ScopeDeniedError("Missing trace_id claim.")

    def _parse_allowlist(claim_name: str) -> frozenset[str] | None:
        raw_list = payload.get(claim_name)
        if raw_list is None:
            return None
        if not isinstance(raw_list, list) or not all(isinstance(v, str) and v.strip() for v in raw_list):
            raise ScopeDeniedError(f"Invalid {claim_name} claim.")
        return frozenset(v.strip() for v in raw_list)

    include_sensitive = payload.get("include_sensitive", False)
    if type(include_sensitive) is not bool:
        raise ScopeDeniedError("Invalid include_sensitive claim.")

    return CallerScope(
        caller_id=caller_id.strip(),
        role=role,
        agent_id=payload.get("agent_id"),
        allowed_departments=_parse_allowlist("allowed_departments"),
        allowed_talukas=_parse_allowlist("allowed_talukas"),
        include_sensitive=include_sensitive,
        case_id=payload.get("case_id"),
        trace_id=trace_id.strip(),
    )
