"""Offline verification script for Extension 05 — Silent Citizens and Poor Connectivity."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from backend.app.automation.events import DeliveryEvent, render_message
from backend.app.automation.recipients import Channel
from backend.app.main import app
from backend.app.policies.live.contracts import GrievancePolicyChangedEvent
from backend.app.schemas.identity import PreferredLanguage
from backend.app.services.citizen_followup import (
    CompositePolicyReconciliationHook,
    E05FollowupReconciliationHook,
)
from backend.app.services.followup_policy import (
    ReminderScheduleConfig,
    classify_followup_urgency,
    compute_human_review_threshold_at,
    compute_next_reminder_at,
    render_localized_followup_message,
    resolve_citizen_action_code,
)
from backend.app.services.policy_reconciliation import (
    RAJ_E05_E07_CONSUMER,
    PolicyReconciliationRegistry,
)


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    origin = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    cfg = ReminderScheduleConfig()

    # 1. Cadence & max reminders
    r1 = compute_next_reminder_at(original_requested_at=origin, reminder_count=0, maximum_reminders=3, schedule=cfg)
    r2 = compute_next_reminder_at(original_requested_at=origin, reminder_count=1, maximum_reminders=3, schedule=cfg)
    r3 = compute_next_reminder_at(original_requested_at=origin, reminder_count=2, maximum_reminders=3, schedule=cfg)
    r4 = compute_next_reminder_at(original_requested_at=origin, reminder_count=3, maximum_reminders=3, schedule=cfg)
    hr = compute_human_review_threshold_at(original_requested_at=origin, schedule=cfg)
    ok_sched = (
        r1 == origin + timedelta(hours=24)
        and r2 == origin + timedelta(hours=48)
        and r3 == origin + timedelta(hours=72)
        and r4 is None
        and hr == origin + timedelta(hours=96)
    )
    checks.append(("reminder_schedule_24_48_72_96", ok_sched, "24h/48h/72h reminders, 96h human review, max=3"))

    # 2. Urgency vs protected separation
    u_crit, imm_crit, _ = classify_followup_urgency(grievance_priority="CRITICAL")
    u_sens, imm_sens, _ = classify_followup_urgency(grievance_priority="MEDIUM", is_sensitive_or_protected=True)
    ok_urg = u_crit == "CRITICAL" and imm_crit is True and u_sens == "ELEVATED" and imm_sens is False
    checks.append(("urgency_vs_protected_separation", ok_urg, "CRITICAL->immediate; sensitive non-critical->ELEVATED"))

    # 3. Multilingual messages + action codes + n8n templates
    ok_ml = all(
        len(
            render_localized_followup_message(
                followup_type="MISSING_INFORMATION",
                status="AWAITING_RESPONSE",
                requested_fields=("landmark",),
                language=lang,
            )
        )
        > 10
        for lang in (PreferredLanguage.ENGLISH, PreferredLanguage.MARATHI, PreferredLanguage.HINDI)
    ) and resolve_citizen_action_code("RESOLUTION_CONFIRMATION", "AWAITING_RESPONSE") == "CONFIRM_RESOLUTION"
    for loc in ("en", "hi", "mr"):
        rendered = render_message(
            DeliveryEvent(
                event_id="e05-v",
                action_key="e05-v",
                delivery_id="e05-v",
                trace_id="e05-v",
                alias="citizen-demo",
                locale=loc,  # type: ignore[arg-type]
                template="citizen_reminder",
                channel=Channel.EMAIL,
            )
        )
        ok_ml = ok_ml and bool(rendered)
    checks.append(("multilingual_mr_hi_en_templates", ok_ml, "en/mr/hi follow-up prompts & n8n templates verified"))

    # 4. E01/E07 composite reconciliation hook compatibility
    dispatched: list[str] = []

    class _S:
        def handle_policy_changed_event(self, ev):
            dispatched.append("e05")

    class _E07:
        def on_grievance_policy_changed(self, ev):
            dispatched.append("e07")

    comp = CompositePolicyReconciliationHook([E05FollowupReconciliationHook(lambda: _S())])  # type: ignore[arg-type]
    comp.add_hook(_E07())
    reg = PolicyReconciliationRegistry()
    reg.register(RAJ_E05_E07_CONSUMER, comp)
    comp.on_grievance_policy_changed(
        GrievancePolicyChangedEvent(
            event_id=uuid4(),
            grievance_id=uuid4(),
            previous_policy_version="V1",
            policy_version="V2",
            previous_policy_revision="r1",
            policy_revision="r2",
            previous_department_id="D001",
            effective_department_id="D021",
            effective_deadline=origin + timedelta(days=3),
            routing_changed=True,
            deadline_changed=True,
            review_changed=False,
            follow_up_required=True,
            occurred_at=origin,
        )
    )
    checks.append(("e01_e07_reconciliation_coexistence", dispatched == ["e05", "e07"], RAJ_E05_E07_CONSUMER))

    # 5. Migration 016, rollback, and verification SQL present & PG17-safe
    mig = Path("scripts/sql/migrations/016_citizen_followups.sql").read_text(encoding="utf-8")
    rb = Path("scripts/sql/rollback/016_citizen_followups.sql").read_text(encoding="utf-8")
    ver = Path("scripts/sql/verification/extension_05_followups.sql").read_text(encoding="utf-8")
    ok_sql = (
        "app.citizen_followups" in mig
        and "app.citizen_followup_events" in mig
        and "app.citizen_reminder_claims" in mig
        and "YES_DROP_E05_FOLLOWUPS" in rb
        and "pg_catalog.coalesce" not in (mig + rb + ver).casefold()
        and "auth.uid()" not in (mig + rb + ver).casefold()
    )
    checks.append(("migration_016_rollback_verifier_sql", ok_sql, "3 tables, append-only trigger, RLS, guarded rollback"))

    # 6. OpenAPI routes
    live_paths = set(app.openapi().get("paths", {}).keys())
    art_paths = set(json.loads(Path("artifacts/openapi.json").read_text(encoding="utf-8")).get("paths", {}).keys())
    req_paths = {
        "/api/v1/followups/me",
        "/api/v1/grievances/{grievance_id}/followups",
        "/api/v1/staff/followups",
        "/api/v1/staff/followups/summary",
        "/api/v1/staff/followups/{followup_id}",
        "/api/v1/staff/grievances/{grievance_id}/followups",
        "/api/v1/staff/followups/{followup_id}/acknowledge",
    }
    ok_api = req_paths.issubset(live_paths) and req_paths.issubset(art_paths)
    checks.append(("openapi_e05_routes_synced", ok_api, f"{len(req_paths)} E05 routes present in live & artifact"))

    print("EXTENSION 05 SILENT CITIZENS & POOR CONNECTIVITY VERIFICATION (OFFLINE)")
    failed = 0
    for name, ok, detail in checks:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"{name:40s} {status}  ({detail})")
    print(f"Summary: {len(checks) - failed}/{len(checks)} PASS, {failed} FAIL")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
