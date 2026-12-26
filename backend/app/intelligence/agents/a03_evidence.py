"""Agent A03 — Scoped Historical Precedent & Evidence Retrieval."""

from __future__ import annotations

from typing import Any

from ..orchestration.contracts import (
    Agent03EvidencePackage,
    AgentId,
    CallerScope,
    RetrievalSearchPort,
)
from ..orchestration.redaction import redact_text
from ..orchestration.state import NyaySaathiGraphState
from .common import make_trace_entry, resolve_caller_scope


class EmptyRetrievalSearchAdapter:
    """Default fail-closed retrieval port returning clean abstention when retrieval is unattached."""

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

    # Citizens can never elevate include_sensitive to retrieve restricted precedents.
    if scope.role == "CITIZEN" and scope.include_sensitive:
        package = Agent03EvidencePackage(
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

    port = retrieval_port or EmptyRetrievalSearchAdapter()
    a01 = state.get("a01") or {}
    a02 = state.get("a02") or {}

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
            results=(),
            abstained=True,
            reason="insufficient_evidence",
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
                results=(),
                abstained=True,
                reason="retrieval_unavailable_fallback",
            )

    refs = tuple(item.evidence_reference for item in package.results)
    trace_entry = make_trace_entry(
        state,
        agent_id=AgentId.A03,
        action="historical_evidence_search",
        outcome="ABSTAINED" if package.abstained else "OK",
        abstained=package.abstained,
        evidence_refs=refs,
        summary=(
            f"abstained={package.abstained}; count={len(package.results)}; "
            f"reason={package.reason or 'matched'}"
        ),
    )
    return {
        "a03": package.model_dump(mode="json"),
        "trace": [trace_entry],
    }
