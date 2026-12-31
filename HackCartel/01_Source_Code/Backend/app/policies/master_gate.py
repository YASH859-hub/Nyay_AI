from ..database.catalog import Category
from ..schemas.grievance import Preview

# Provisional V9 threshold. This endpoint cannot authorize an action.
MIN_CONFIDENCE = 0.90


def evaluate(draft: Preview, policy: Category | None):
    rules = []
    if not policy:
        rules.append("R3_UNKNOWN_CATEGORY")
    else:
        if policy.sensitive:
            rules.append("R1_SENSITIVE")
        if policy.identity_hiding:
            rules.append("R5_HIDE_IDENTITY")
        if not policy.auto_resolution_allowed:
            rules.append("R6_AUTOMATION_DENIED")
        if policy.default_priority == "CRITICAL":
            rules.append("CRITICAL_PRIORITY")
    if draft.survival_risk is True:
        rules.append("R2_SURVIVAL")
    elif draft.survival_risk is None:
        rules.append("R3_UNASSESSED_HARDSHIP")
    if draft.confidence is None or draft.confidence < MIN_CONFIDENCE:
        rules.append("R3_UNCERTAIN")
    return {
        "preview_only": True,
        "decision": "HUMAN_REVIEW" if rules else "REQUIRES_ACTION_VERIFICATION",
        "rules": rules or ["R4_ROUTINE_CANDIDATE"],
        "hide_identity": not policy or policy.identity_hiding or policy.sensitive,
        "priority": "CRITICAL" if draft.survival_risk else (policy.default_priority if policy else None),
        "department_id": policy.responsible_department_id if policy else None,
        "default_assignee": policy.default_assignee if policy else None,
        "sla_days": policy.sla_days if policy else None,
        "can_close": False,
    }
