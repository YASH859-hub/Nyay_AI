# Scoped MCP Read Tools Contract (D04)

> **Status:** Draft for review with **Yash** (`dev/yash`, MCP client & caller scope owner).
> **Server:** One internal Streamable HTTP MCP server (`mcp_server/server.py`).
> **Safety rule:** Read-only only. **No arbitrary SQL, no write tools, no outbound network/directory contacts.** Caller scope is enforced on the server *before ranking* and *before returning records*.

---

## 1. Shared Caller Scope (Proposed — Yash to Confirm)

Every tool invocation carries a verified server-side `CallerScope` (never trusted directly from client input):

```json
{
  "caller_id": "officer-001",
  "role": "OFFICER",
  "agent_id": "A03",
  "allowed_departments": ["D015"],
  "allowed_talukas": ["Hadgaon"],
  "include_sensitive": false,
  "case_id": "GRV-NEW-001",
  "trace_id": "trace-example-001"
}
```

- **Default deny:** Missing, expired, or invalid `CallerScope` returns `SCOPE_DENIED` without querying records.
- **Role / case isolation:** Citizens can read only their own `case_id`; officers can read only assigned/jurisdiction rows; `include_sensitive=true` requires explicit authorization and logs an audit event.
- **Bounded responses:** List/search tools enforce a hard `k` limit (default `3`, max `15`) and redact PII before returning text.
- **Untrusted data:** Returned complaint/history text is data only and must never authorize policy decisions or writes.

---

## 2. The 14 Read-Only Tools

| # | Tool Name | Tool Module | Consumer | Scope Check | Key Inputs | Key Returned Fields |
|---:|---|---|---|---|---|---|
| 1 | `get_categories` | `category_tools.py` | A01 | Authenticated internal caller | `include_inactive: bool = false` | `category_id`, `category`, `subcategory`, `responsible_department_id`, `sla_days`, `default_priority` |
| 2 | `list_talukas` | `category_tools.py` | A01 | Authenticated internal caller | `none` | `talukas[]` (16 district taluka names) |
| 3 | `get_department` | `department_tools.py` | A01 | Authenticated internal caller (never returns contact fields/webhooks) | `department_id: str` | `department_id`, `department_name`, `service_scope`, `jurisdiction_type` |
| 4 | `get_category_policy` | `category_tools.py` | A01 / A02 | Authenticated internal caller; reads current master | `category_id: str` | `category_id`, `responsible_department_id`, `default_assignee`, `sla_days`, `sensitive`, `identity_hiding`, `auto_resolution_allowed`, `default_priority`, `policy_note` |
| 5 | `semantic_search` | `retrieval_tools.py` | A03 | `status in {Resolved, Closed}`, non-sensitive unless authorized, optional `category_id`/`taluka` filter applied **before** vector ranking | `query: str` (redacted), `locale: en\|hi\|mr`, `category_id?: str`, `taluka?: str`, `k: int = 3` (max `15`) | `results[]`: `history_id`, `evidence_reference`, `category_id`, `department_id`, `taluka`, `resolution_status`, `score_type: "cosine_similarity"`, `score`, `why_relevant`; `abstained`, `reason` *(raw text/vectors never returned by vector layer)* |
| 6 | `lexical_search` | `retrieval_tools.py` | A03 | Same pre-ranking filter as `semantic_search` | `query: str` (redacted), `locale: en\|hi\|mr`, `category_id?: str`, `taluka?: str`, `k: int = 3` (max `15`) | Same evidence schema with `score_type: "lexical_score"` |
| 7 | `get_historical_case` | `retrieval_tools.py` | A03 | Deny sensitive/`identity_hiding` rows unless authorized; exclude unresolved rows from resolution evidence | `history_id: str` | `history_id`, `category_id`, `department_id`, `taluka`, `status`, `complaint_text_redacted`, `resolution_text_redacted`, `resolution_actor`, `data_origin` |
| 8 | `search_active_cases` | `incident_tools.py` | A04 | `status in {Submitted, In Progress}`, scoped to allowed taluka/department; sensitive cases masked/excluded | `query: str` (redacted), `category_id?: str`, `taluka?: str`, `days_window: int = 14`, `k: int = 10` (max `15`) | `cases[]`: `grievance_id`, `category_id`, `taluka`, `locality`, `submission_date`, `status`, `complaint_text_redacted`, `score_type`, `score` |
| 9 | `get_incident_candidates` | `incident_tools.py` | A04 | Same active-case scope; returns review candidates only (never auto-merges) | `grievance_id: str`, `days_window: int = 14`, `k: int = 5` | `candidate_incident_id`, `matching_factors[]`, `differences[]`, `time_window`, `review_recommendation`, `member_grievance_ids[]` |
| 10 | `get_open_grievances` | `grievance_tools.py` | A05 | Officer/supervisor jurisdiction scope; redacts citizen identity on protected rows | `department_id?: str`, `taluka?: str`, `limit: int = 50` (max `100`) | `grievances[]`: `grievance_id`, `category_id`, `department_id`, `taluka`, `priority`, `sla_days`, `submission_date`, `status`, `identity_hidden` |
| 11 | `get_sla_policy` | `sla_tools.py` | A05 | Authenticated internal caller; reads current master | `category_id: str` | `category_id`, `sla_days`, `default_priority`, `sensitive`, `policy_note` |
| 12 | `get_case_timeline` | `grievance_tools.py` | A05 / A06 | Strict case ownership / jurisdiction check; redacted event summaries only | `grievance_id: str` | `grievance_id`, `events[]`: `event_id`, `timestamp_utc`, `actor_type`, `event_type`, `summary_redacted`, `trace_id` |
| 13 | `get_resolution_proposal` | `grievance_tools.py` | A06 | Strict case ownership / jurisdiction check; never allows closing sensitive cases | `grievance_id: str` | `grievance_id`, `proposal_status`, `proposed_action_redacted`, `evidence_history_ids[]`, `requires_human_review`, `requires_citizen_confirmation`, `can_close` |
| 14 | `get_grievance_status` | `grievance_tools.py` | A01 / A06 | Strict citizen-owns-case or officer-jurisdiction check | `grievance_id: str` | `grievance_id`, `status`, `priority`, `department_id`, `sla_days`, `incident_group_id`, `reopened`, `updated_at_utc` |

---

## 3. Error & Abstention Envelope

All tools return structured errors (never stack traces, SQL, or secrets):

| Code | When Returned | Caller Behavior |
|---|---|---|
| `SCOPE_DENIED` | Caller lacks permission for role, department, taluka, case, or sensitive flag | Do not retry with broader scope; log redacted audit event |
| `NOT_FOUND` | Unknown ID within authorized scope | Surface missing record; do not leak whether restricted ID exists |
| `INSUFFICIENT_EVIDENCE` | Retrieval finds no match above threshold (`results: []`) | Set `abstained: true`; never invent a citation |
| `TIMEOUT_FALLBACK` | Reranker or optional model times out | Return filtered fused results and label fallback in trace |

---

## 4. Sample Tool Call & Responses

### Allowed Call — `semantic_search` (`RET-Q01`)

**Request:**
```json
{
  "tool": "semantic_search",
  "arguments": {
    "query": "Problem with ration distribution for beneficiary in Hadgaon Town",
    "locale": "en",
    "category_id": "C025",
    "taluka": "Hadgaon",
    "k": 3
  },
  "caller_scope": {
    "caller_id": "svc-agent-03",
    "role": "SYSTEM_AGENT",
    "agent_id": "A03",
    "allowed_departments": ["D015"],
    "allowed_talukas": ["Hadgaon"],
    "include_sensitive": false,
    "case_id": "GRV-NEW-001",
    "trace_id": "trace-d04-sample-01"
  }
}
```

**Response (sample shape before embeddings are wired in D05–D07):**
```json
{
  "tool": "semantic_search",
  "status": "ok",
  "abstained": false,
  "reason": null,
  "fallback_used": false,
  "model_version": "d128750597153bb5987e10b1c3493a34e5a4502a",
  "embedding_model": "intfloat/multilingual-e5-base",
  "embedding_dimension": 768,
  "results": [
    {
      "history_id": "GRV-00008",
      "evidence_reference": "history:GRV-00008",
      "category_id": "C025",
      "department_id": "D015",
      "taluka": "Hadgaon",
      "resolution_status": "COMPLETED",
      "score_type": "cosine_similarity",
      "score": 0.91,
      "why_relevant": "Matches ration distribution (C025) in Hadgaon Town; completed non-sensitive precedent."
    }
  ]
}
```

> Note: `0.91` above is an illustrative schema sample only. Actual scores will be computed and benchmarked in **D05–D11**, and never treated as blocker probabilities.

### Denied Call — Sensitive / Out-of-Scope `get_historical_case`

**Response:**
```json
{
  "tool": "get_historical_case",
  "status": "error",
  "error_code": "SCOPE_DENIED",
  "message": "Caller is not authorized to access this record.",
  "trace_id": "trace-d04-sample-02"
}
```

---

## 5. Confirmed Decisions from Yash (2026-12-26)

1. **`CallerScope` authentication:** Short-lived server-signed HS256 JWT minted by FastAPI (no unsigned raw headers). Missing, invalid, or expired tokens return `SCOPE_DENIED`. Implemented in `mcp_server/auth.py`.
2. **Defaults & A06 Phase 5C shapes:**
   - `include_sensitive: false` (A03/A04) and `days_window: 14` (`search_active_cases`) confirmed.
   - `get_case_timeline` aligns with `CitizenTimelineEvent` (`occurred_at`, uppercase Phase 5C `event_type`/`status`, `actor_type`, sanitized `metadata`, `summary_redacted`, `trace_id`).
   - `get_resolution_proposal` aligns with `CitizenResolutionCycleItem` (`resolution_id`, `resolution_cycle`, `resolved_at`, `resolved_within_sla`, `proposal_status`, `proposed_action_redacted`, `evidence_refs`, `requires_human_review`, `requires_citizen_confirmation: true`, `can_close: false`, `dispute_rights_preserved: true`, `veto_reasons`).
3. **Live A04 contract (`GrievanceRepository`):** Maps `id -> grievance_id` (+ `tracking_number`), `title`, `description`, `location_description`, `original_language`, `category_id`, `department_id`, `taluka_name`, `submitted_at`, and active statuses `{"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED"}`. Fails closed if ANY of `is_sensitive`, `identity_hiding`, `current_category_sensitive`, or `current_category_identity_hiding` is `true` or missing.
4. **P5 Analytics:** Live SLA alerts belong to Raj (`A05`); base historical stats remain in `HistoricalGrievanceRepository` (`get_resolution_statistics`, `get_sla_statistics`).
