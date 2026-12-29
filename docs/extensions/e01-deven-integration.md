# E01 Backend Integration Contract — Deven (`E03` Coordination & `E06` Hotspots)

> **Status**: Contract checkpoint ready for immediate import. Uses zero-side-effect imports from `backend.app.policies.live`.

## 1. Python Imports & Dependency Injection

```python
from backend.app.policies.live import (
    DepartmentRoutingContext,
    EffectivePolicy,
    GrievancePolicyChangedEvent,
    InMemoryFixtureLivePolicyResolver,  # UNIT TESTS ONLY
    LivePolicyResolverPort,
    PolicyChangeReconciliationHook,
)
```

Inject `LivePolicyResolverPort` into E03 / E06 services (synchronous SQLAlchemy `Session` injected by FastAPI/service factory — never open hidden global transactions):

```python
class DepartmentCoordinationService:
    def __init__(self, policy_resolver: LivePolicyResolverPort) -> None:
        self._policy = policy_resolver

    def get_routing_context(self, grievance_id: UUID) -> DepartmentRoutingContext:
        eff: EffectivePolicy = self._policy.get_effective_policy_for_grievance(
            grievance_id=grievance_id
        )
        return eff.to_department_routing_context()
```

## 2. Fields Available in `DepartmentRoutingContext`
- `effective_department_id` (supports `D001–D028`)
- `effective_department_name`
- `effective_assignee` (duty officer for the **effective** department, including local-rule overrides)
- `mock_webhook_id` (synthetic mock endpoint ID only — never contact real government addresses)
- `effective_sla_days` and `effective_deadline` (timezone-aware UTC)
- `policy_version`, `policy_revision`
- `human_review_required`, `identity_protected`, `auto_resolution_eligible`

## 3. Policy-Change Reconciliation Hook (`GRIEVANCE_POLICY_CHANGED`)

Implement `PolicyChangeReconciliationHook`:

```python
class E03PolicyReconciler:
    def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
        # 1. Deduplicate strictly by event.event_id (deterministic UUIDv5)
        # 2. If event.routing_changed is True, reconcile open E03 tasks/dependencies safely
        # 3. NEVER auto-complete, auto-cancel, or blindly transfer linked work orders
        # 4. NEVER issue live HTTP calls inside the activation DB transaction
        ...
```

### Event Payload Guarantee (PII-Free)
- Contains: `event_type="GRIEVANCE_POLICY_CHANGED"`, `event_id` (deterministic UUIDv5 over `grievance_id + previous_policy_revision -> policy_revision`), `grievance_id`, `previous_policy_version`, `policy_version`, `previous_department_id`, `effective_department_id`, `effective_deadline`, `routing_changed`, `deadline_changed`, `review_changed`, `follow_up_required`, `occurred_at`.
- Contains **zero** citizen raw text, citizen identity, or credentials.
- Duplicate activation of an identical snapshot emits **zero** duplicate events.

## 4. Isolated Unit Testing Without PostgreSQL

Use `InMemoryFixtureLivePolicyResolver` (explicitly marked `is_test_fixture = True`) inside `backend/tests/` for E03/E06 unit tests. In live production / PostgreSQL integration tests, inject `DatabaseLivePolicyResolver(session)`.

## 5. Reserved Migrations
- `014_*.sql` — Deven (E03 department coordination / transfer-loop guards)
- `017_*.sql` — Deven (E06 hotspots, if needed)
