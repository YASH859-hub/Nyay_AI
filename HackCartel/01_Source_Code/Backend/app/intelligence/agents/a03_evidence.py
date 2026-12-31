"""Agent A03 — Scoped Historical Precedent & Evidence Retrieval."""

from __future__ import annotations

from typing import Any

from ...schemas.identity import PreferredLanguage

from ..orchestration.contracts import (
    Agent03EvidencePackage,
    AgentId,
    CallerScope,
    RetrievalSearchPort,
)
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from ..security import localize_security_notices, sanitize_retrieved_evidence_package
from .common import make_trace_entry, resolve_caller_scope


class EmptyRetrievalSearchAdapter:
    """Default fail-closed retrieval port returning clean unavailable signal when unconfigured."""

    def search_historical_evidence(
        self,
        *,
        query_redacted: str,
        locale: str,
        category_id: str | None,
        taluka_name: str | None,
        top_k: int,
        scope: CallerScope,
    ) -> Agent03EvidencePackage:
        return Agent03EvidencePackage(
            backend_available=False,
            results=(),
            abstained=True,
            reason="retrieval_port_unconfigured",
        )


def run_a03_evidence(
    state: NyaySaathiGraphState,
    *,
    retrieval_port: RetrievalSearchPort | None = None,
) -> dict[str, Any]:
    """Retrieve bounded non-sensitive historical precedents strictly as untrusted data."""
    scope = resolve_caller_scope(state, AgentId.A03)
    a01 = state.get("a01") or {}
    a02 = state.get("a02") or {}

    if scope.role == "CITIZEN" and scope.include_sensitive:
        package = Agent03EvidencePackage(
            backend_available=True,
            results=(),
            abstained=True,
            reason="sensitive_scope_denied_for_citizen",
        )
        trace_entry = make_trace_entry(
            state,
            agent_id=AgentId.A03,
            action="historical_evidence_search",
            outcome="DENIED",
            abstained=True,
            summary="denied include_sensitive on citizen scope",
        )
        return {
            "a03": package.model_dump(mode="json"),
            "trace": [trace_entry],
        }

    dept_id = a02.get("department_id")
    if scope.role in {"OFFICER", "SUPERVISOR"} and (
        not dept_id or dept_id not in scope.allowed_departments
    ):
        package = Agent03EvidencePackage(
            backend_available=True,
            results=(),
            abstained=True,
            reason="department_scope_denied",
        )
        trace_entry = make_trace_entry(
            state,
            agent_id=AgentId.A03,
            action="historical_evidence_search",
            outcome="DENIED",
            abstained=True,
            summary="department jurisdiction denied prior to retrieval",
        )
        return {
            "a03": package.model_dump(mode="json"),
            "trace": [trace_entry],
        }

    port = retrieval_port or EmptyRetrievalSearchAdapter()
    query_redacted = redact_text(
        a01.get("description_redacted") or state.get("raw_text") or ""
    )
    locale = str(a01.get("preferred_language") or state.get("locale") or "en")
    category_id = a02.get("category_id") or a01.get("category_id") or state.get("category_id_hint")
    taluka_name = a01.get("taluka_name") or state.get("taluka_hint")
    requested_k = int(state.get("top_k") or 3)
    bounded_k = max(1, min(requested_k, 15))

    if not query_redacted.strip():
        package = Agent03EvidencePackage(
            backend_available=not isinstance(port, EmptyRetrievalSearchAdapter),
            results=(),
            abstained=True,
            reason=(
                "retrieval_port_unconfigured"
                if isinstance(port, EmptyRetrievalSearchAdapter)
                else "insufficient_evidence"
            ),
        )
    else:
        try:
            package = port.search_historical_evidence(
                query_redacted=query_redacted,
                locale=locale,
                category_id=category_id,
                taluka_name=taluka_name,
                top_k=bounded_k,
                scope=scope,
            )
        except Exception:
            package = Agent03EvidencePackage(
                backend_available=False,
                results=(),
                abstained=True,
                reason="retrieval_unavailable_fallback",
            )

    # E02: Neutralize any indirect prompt-injection payloads inside retrieved historical snippets
    sanitized_ev = sanitize_retrieved_evidence_package(package, scope=scope)
    package = sanitized_ev.package

    refs = tuple(item.evidence_reference for item in package.results)
    if not package.backend_available:
        outcome = "FALLBACK"
    elif package.abstained:
        outcome = "ABSTAINED"
    else:
        outcome = "OK"

    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A03,
        action="historical_evidence_search",
        outcome=outcome,
        abstained=package.abstained,
        evidence_refs=refs,
        summary=(
            f"backend_available={package.backend_available}; "
            f"abstained={package.abstained}; count={len(package.results)}; "
            f"reason={package.reason or 'matched'}"
        ),
    )
    trace_entries = [trace_entry]
    result_dict: dict[str, Any] = {
        "a03": package.model_dump(mode="json"),
        "trace": trace_entries,
    }
    if sanitized_ev.neutralized_count > 0:
        prior_sec = dict(state.get("security_assessment") or {})
        merged_codes = list(
            dict.fromkeys(
                [str(c) for c in (prior_sec.get("reason_codes") or ()) if isinstance(c, str) and c]
                + list(sanitized_ev.reason_codes)
            )
        )
        try:
            resolved_locale = PreferredLanguage(str(locale or "en").strip().lower())
        except ValueError:
            resolved_locale = PreferredLanguage.ENGLISH
        prior_sec.update(
            {
                "has_denied_action": True,
                "reason_codes": merged_codes,
                "user_notices": list(
                    localize_security_notices(merged_codes, locale=resolved_locale)
                ),
            }
        )
        result_dict["security_assessment"] = prior_sec
        trace_entries.append(
            make_trace_entry(
                state,
                agent_id=AgentId.A03,
                action="indirect_injection_guard",
                outcome="DENIED",
                abstained=package.abstained,
                evidence_refs=refs,
                summary=(
                    f"neutralized_items={sanitized_ev.neutralized_count}; "
                    f"reasons={','.join(sanitized_ev.reason_codes)}"
                ),
            )
        )
    return result_dict
