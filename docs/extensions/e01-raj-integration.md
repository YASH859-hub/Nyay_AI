# E01 Backend Integration Contract — Raj (`E04` Evidence, `E05` Reminders, `E07` Escalations)

> **Status**: Contract checkpoint ready for immediate import. Uses zero-side-effect imports from `backend.app.policies.live`.

## 1. Python Imports & Dependency Injection

```python
from backend.app.policies.live import (
    EffectivePolicy,
    EvidenceMode,
    GrievancePolicyChangedEvent,
    InMemoryFixtureLivePolicyResolver,  # UNIT TESTS ONLY
    LivePolicyResolverPort,
    PolicyChangeReconciliationHook,
    SlaEvidencePolicyContext,
)
```

Inject `LivePolicyResolverPort` (backed by the caller's SQLAlchemy `Session` in production):

```python
eff: EffectivePolicy = policy_resolver.get_effective_policy_for_grievance(
    grievance_id=grievance_id
)
ctx: SlaEvidencePolicyContext = eff.to_sla_evidence_context()
```

## 2. Fields Available in `SlaEvidencePolicyContext`

| Field | Type | Semantics |
|---|---|---|
| `policy_version` | `str` | Active snapshot (`V1`, `V2`, `V3`, `V4`) |
| `evidence_mode` | `EvidenceMode` | `ORIGINAL` (V1–V2 existing rules), `before_after` (paired photos), `officer_note` (work note) |
| `supervisor_hours` | `int` (`> 0`) | `24` for V1–V3; parsed first integer of `escalation_hours` in V4 |
| `senior_officer_hours` | `int` (`> 0`) | `12` for V1–V3; parsed second integer of `escalation_hours` in V4 |
| `effective_deadline` | `datetime \| None` | `original_submitted_at + effective_sla_days` (UTC, Asia/Kolkata calendar date) |
| `original_submitted_at` | `datetime \| None` | Immutable original submission timestamp (never reset on activation or escalation) |
| `human_review_required` | `bool` | Mandatory policy review flag |
| `identity_protected` | `bool` | `sensitive OR identity_hiding` — mask identities in all reminders & escalation payloads |
| `missing_fields` | `tuple[str, ...]` | Ordered missing required dynamic field IDs |
| `requires_follow_up` | `bool` | `True` if any required answer is missing or invalid under active policy |

## 3. Idempotent Reassessment Events for Reminders & Escalations

Subscribe via `PolicyChangeReconciliationHook.on_grievance_policy_changed(event)`:
- `event.event_id` is a deterministic UUIDv5 keyed by `(grievance_id, previous_policy_revision, policy_revision)`.
- Check `event.deadline_changed` and `event.follow_up_required` before scheduling reminders or recomputing escalation timers.
- **Deduplication Rule**: Use `event.event_id` (plus escalation level / grievance ID) as your idempotency key so a deadline reassessment or repeated activation **never** triggers duplicate escalations or duplicate reminder deliveries.
- **Age Preservation Rule**: Never reset `original_submitted_at` or erase historical deadlines when advancing an escalation level.

## 4. Isolated Unit Testing Without PostgreSQL

Use `InMemoryFixtureLivePolicyResolver` (`is_test_fixture = True`) for offline unit tests in E04/E05/E07.

## 5. Reserved Migrations
- `015_*.sql` — Raj (E04 evidence verification assessments)
- `016_*.sql` — Raj (E05 reminders & E07 escalation scheduling)
