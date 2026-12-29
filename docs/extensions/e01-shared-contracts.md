# Extension 01 — Shared Live Policy & Dynamic Schema Contracts (`e01-live-policy-v1`)

> **Status**: Contract checkpoint published. Endpoint contracts listed here are **proposed integration contracts** until their live PostgreSQL-backed implementation passes automated CI verification.

## 1. Zero-Side-Effect Python Contract Modules

| File | Purpose |
|---|---|
| `backend/app/policies/live/contracts.py` | Immutable Pydantic v2 models (`EffectivePolicy`, `DynamicFieldDefinition`, `FieldValidationIssue`, `DynamicAnswerValidationResult`, `ActivePolicySummary`, `DepartmentRoutingContext`, `SlaEvidencePolicyContext`, `GrievancePolicyChangedEvent`) and protocols (`LivePolicyResolverPort`, `PolicyChangeReconciliationHook`) plus isolated test-only `InMemoryFixtureLivePolicyResolver`. |
| `backend/app/policies/live/__init__.py` | Lightweight re-export surface. Importing triggers **zero** DB connections, env loads, AI models, or network calls. |
| `backend/app/schemas/live_policy.py` | Public citizen-safe, staff-authorized, and administrator REST API request/response schemas. |
| `artifacts/contracts/live-policy-v1.json` | Machine-readable JSON Schemas and Pydantic-validated payload examples. |

## 2. Migration Ownership Reservation

| Migration | Owner | Scope |
|---|---|---|
| `013_live_policy_schema.sql` | Yash | Live policies, dynamic fields, effective grievance policy, field answers, activation & policy history |
| `014_*.sql` | Deven | Department coordination, dependency graphs, transfer-loop protection (E03) |
| `015_*.sql` | Raj | Evidence verification assessments (E04) |
| `016_*.sql` | Raj | Escalations and backend reminders (E05/E07) |
| `017_*.sql` | Deven | Recurring hotspots (E06, if needed) |

## 3. Core Invariants Across All Extensions

1. **Original Snapshots Remain Immutable**: `app.grievances.submitted_at`, `sla_days`, `sla_due_at`, `category_id`, `is_sensitive`, and `identity_hiding` are trigger-protected and never modified. Effective policy lives in `app.grievance_effective_policies`.
2. **Effective Deadline Semantics**: `effective_deadline = original_submitted_at + effective_sla_days calendar days` (`Asia/Kolkata` calendar semantics, stored as timezone-aware UTC `timestamptz`). Never computed from policy activation time.
3. **Privacy & Protection Veto**:
   - `identity_protected = sensitive OR identity_hiding`
   - `human_review_required = sensitive OR identity_hiding OR (NOT master_auto_resolution_allowed) OR local_rule.require_review`
   - Local `require_review=False` **never** weakens master protection.
   - Citizen API responses **never** include `mock_webhook_id`, `effective_assignee`, internal `review_reasons`, or internal assignment IDs.
4. **Dynamic Field Validation Codes**:
   `FIELD_REQUIRED`, `INVALID_TEXT`, `INVALID_INTEGER`, `INTEGER_OUT_OF_RANGE`, `INVALID_BOOLEAN`, `INVALID_ENUM`, `UNKNOWN_FIELD`, `INVALID_ANSWER_OBJECT`.
   - `false` is a valid boolean, never treated as missing.
   - Python `bool` is never accepted as an `integer`.
   - Numeric strings (`"5"`) and floats (`1.5`) are rejected for `integer`.
5. **Escalation & Evidence Defaults**:
   - `V1–V2` evidence mode: `EvidenceMode.ORIGINAL` (lowercase `"original"` in evaluation fingerprints).
   - `V3–V4` evidence mode: `before_after` or `officer_note`.
   - `V1–V3` escalation windows: `supervisor_hours = 24`, `senior_officer_hours = 12` (`"24|12"`).
   - `V4` escalation windows: parsed from `escalation_hours` (`"<sup_h>|<senior_h>"`).

## 4. Team Integration Guides

- Frontend (Haroon): `docs/extensions/e01-haroon-frontend.md`
- E03/E06 (Deven): `docs/extensions/e01-deven-integration.md`
- E04/E05/E07 (Raj): `docs/extensions/e01-raj-integration.md`
