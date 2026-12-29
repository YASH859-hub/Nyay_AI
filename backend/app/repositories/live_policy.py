"""PostgreSQL repository for Extension 01 live policy snapshots, effective policies, and answers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.category import GrievanceCategory
from ..models.department import Department
from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_workflow import GrievanceAssignment
from ..models.live_policy import (
    GrievanceEffectivePolicy,
    GrievanceFieldAnswer,
    GrievancePolicyHistory,
    PolicyActivationEvent,
    PolicyCategory,
    PolicyDepartment,
    PolicyField,
    PolicyLocalRule,
    PolicyReconciliationDelivery,
    PolicyVersion,
)
from ..policies.live.contracts import (
    ActivePolicySummary,
    DynamicFieldDefinition,
    DynamicFieldType,
    EffectivePolicy,
    EvidenceMode,
    GrievancePolicyChangedEvent,
)
from ..policies.live.loader import (
    PolicyCategoryRecord,
    PolicyDepartmentRecord,
    PolicyLocalRuleRecord,
    PolicySnapshot,
    compute_snapshot_fingerprint,
)

LIVE_POLICY_LOCK_KEY = 90130001
BASELINE_V1_ACTIVATED_AT = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)


class LivePolicyRepository:
    """Transactional persistence layer for versioned policy snapshots and grievance effective policies."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def tables_present(self) -> bool:
        try:
            reg = self._session.execute(
                text("SELECT pg_catalog.to_regclass('app.policy_versions')")
            ).scalar_one_or_none()
            return reg is not None
        except Exception:
            return False

    def acquire_exclusive_policy_lock(self) -> None:
        self._session.execute(
            text("SELECT pg_catalog.pg_advisory_xact_lock(:key)"),
            {"key": LIVE_POLICY_LOCK_KEY},
        )

    def acquire_shared_policy_lock(self) -> None:
        self._session.execute(
            text("SELECT pg_catalog.pg_advisory_xact_lock_shared(:key)"),
            {"key": LIVE_POLICY_LOCK_KEY},
        )

    def get_active_version_row(self) -> PolicyVersion | None:
        if not self.tables_present():
            return None
        stmt = select(PolicyVersion).where(PolicyVersion.is_active.is_(True)).limit(1)
        return self._session.execute(stmt).scalar_one_or_none()

    def get_version_row_by_name(self, policy_version: str) -> PolicyVersion | None:
        if not self.tables_present():
            return None
        stmt = select(PolicyVersion).where(PolicyVersion.policy_version == policy_version).limit(1)
        return self._session.execute(stmt).scalar_one_or_none()

    def get_version_row_by_id(self, policy_version_id: UUID) -> PolicyVersion | None:
        if not self.tables_present():
            return None
        return self._session.get(PolicyVersion, policy_version_id)

    def get_department_by_id(self, department_id: str) -> Department | None:
        return self._session.get(Department, department_id)

    def get_category_by_id(self, category_id: str) -> GrievanceCategory | None:
        return self._session.get(GrievanceCategory, category_id)

    def load_snapshot_by_version_row(self, version_row: PolicyVersion) -> PolicySnapshot:
        """Load any persisted PolicySnapshot (active or historical) by its PolicyVersion row."""
        dept_rows = self._session.execute(
            select(PolicyDepartment)
            .where(PolicyDepartment.policy_version_id == version_row.id)
            .order_by(PolicyDepartment.department_id)
        ).scalars().all()
        field_rows = self._session.execute(
            select(PolicyField)
            .where(PolicyField.policy_version_id == version_row.id)
            .order_by(PolicyField.display_order, PolicyField.field_id)
        ).scalars().all()
        cat_rows = self._session.execute(
            select(PolicyCategory)
            .where(PolicyCategory.policy_version_id == version_row.id)
            .order_by(PolicyCategory.category_id)
        ).scalars().all()
        rule_rows = self._session.execute(
            select(PolicyLocalRule)
            .where(PolicyLocalRule.policy_version_id == version_row.id)
            .order_by(PolicyLocalRule.category_id, PolicyLocalRule.taluka_name)
        ).scalars().all()

        departments = {
            d.department_id: PolicyDepartmentRecord(
                department_id=d.department_id,
                department_name=d.department_name,
                service_scope=d.service_scope,
                jurisdiction_type=d.jurisdiction_type,
                jurisdiction_mapping=d.jurisdiction_mapping,
                contact_email_demo=d.contact_email_demo,
                contact_channel=d.contact_channel,
                mock_webhook_id=d.mock_webhook_id,
                is_real_contact=bool(d.is_real_contact),
                notes=d.notes,
            )
            for d in dept_rows
        }
        fields = {
            f.field_id: DynamicFieldDefinition(
                field_id=f.field_id,
                prompt=f.prompt,
                type=DynamicFieldType(f.field_type),
                required=True,
                minimum=f.minimum_value,
                maximum=f.maximum_value,
                options=tuple(f.enum_options or ()),
            )
            for f in field_rows
        }
        categories = {
            c.category_id: PolicyCategoryRecord(
                category_id=c.category_id,
                category=c.category,
                subcategory=c.subcategory,
                responsible_department_id=c.responsible_department_id,
                responsible_department=c.responsible_department,
                default_assignee=c.default_assignee,
                sla_days=int(c.sla_days),
                sensitive=bool(c.sensitive),
                identity_hiding=bool(c.identity_hiding),
                default_priority=str(c.default_priority),
                auto_resolution_allowed=bool(c.auto_resolution_allowed),
                policy_note=c.policy_note,
                required_field_ids=tuple(str(x) for x in (c.required_field_ids or ())),
                evidence_mode=EvidenceMode(c.evidence_mode),
                supervisor_hours=int(c.supervisor_hours),
                senior_officer_hours=int(c.senior_officer_hours),
            )
            for c in cat_rows
        }
        local_rules = {
            (r.category_id, r.taluka_name): PolicyLocalRuleRecord(
                category_id=r.category_id,
                taluka_name=r.taluka_name,
                department_id=r.department_id,
                sla_days=int(r.sla_days),
                require_review=bool(r.require_review),
            )
            for r in rule_rows
        }
        dept_assignees = {
            d.department_id: f"{d.department_name} - Duty Officer (Demo)"
            for d in departments.values()
        }
        for c in categories.values():
            if c.responsible_department_id in dept_assignees and c.default_assignee:
                dept_assignees[c.responsible_department_id] = c.default_assignee

        return PolicySnapshot(
            policy_version=version_row.policy_version,
            snapshot_fingerprint=version_row.snapshot_fingerprint,
            departments=departments,
            categories=categories,
            local_rules=local_rules,
            fields=fields,
            department_assignees=dept_assignees,
        )

    def load_snapshot_by_version_id(self, policy_version_id: UUID) -> PolicySnapshot | None:
        version_row = self.get_version_row_by_id(policy_version_id)
        if version_row is None:
            return None
        return self.load_snapshot_by_version_row(version_row)

    def load_baseline_v1_snapshot_from_db(self) -> tuple[PolicySnapshot, ActivePolicySummary]:
        """Build V1 snapshot dynamically from live app.department_directory & app.grievance_category_master."""
        dept_rows = self._session.execute(
            select(Department).order_by(Department.department_id)
        ).scalars().all()
        cat_rows = self._session.execute(
            select(GrievanceCategory).order_by(GrievanceCategory.category_id)
        ).scalars().all()

        departments: dict[str, PolicyDepartmentRecord] = {
            d.department_id: PolicyDepartmentRecord(
                department_id=d.department_id,
                department_name=d.department_name,
                service_scope=d.service_scope,
                jurisdiction_type=d.jurisdiction_type,
                jurisdiction_mapping=d.jurisdiction_mapping,
                contact_email_demo=d.contact_email_demo,
                contact_channel=d.contact_channel,
                mock_webhook_id=d.mock_webhook_id,
                is_real_contact=bool(d.is_real_contact),
                notes=d.notes,
            )
            for d in dept_rows
        }
        categories: dict[str, PolicyCategoryRecord] = {
            c.category_id: PolicyCategoryRecord(
                category_id=c.category_id,
                category=c.category,
                subcategory=c.subcategory,
                responsible_department_id=c.responsible_department_id,
                responsible_department=c.responsible_department,
                default_assignee=c.default_assignee,
                sla_days=int(c.sla_days),
                sensitive=bool(c.sensitive),
                identity_hiding=bool(c.identity_hiding),
                default_priority=str(c.default_priority),
                auto_resolution_allowed=bool(c.auto_resolution_allowed),
                policy_note=c.policy_note,
                required_field_ids=(),
                evidence_mode=EvidenceMode.ORIGINAL,
                supervisor_hours=24,
                senior_officer_hours=12,
            )
            for c in cat_rows
        }
        dept_assignees = {
            d.department_id: f"{d.department_name} - Duty Officer (Demo)"
            for d in departments.values()
        }
        for c in categories.values():
            if c.responsible_department_id in dept_assignees and c.default_assignee:
                dept_assignees[c.responsible_department_id] = c.default_assignee

        fp = compute_snapshot_fingerprint(
            policy_version="V1",
            departments=departments,
            categories=categories,
            local_rules={},
            fields={},
        )
        revision = f"v1-{fp[:12]}"
        snapshot = PolicySnapshot(
            policy_version="V1",
            snapshot_fingerprint=fp,
            departments=departments,
            categories=categories,
            local_rules={},
            fields={},
            department_assignees=dept_assignees,
        )
        summary = ActivePolicySummary(
            policy_version="V1",
            policy_revision=revision,
            activated_at=BASELINE_V1_ACTIVATED_AT,
            category_count=len(categories),
            department_count=len(departments),
            field_count=0,
            local_rule_count=0,
            snapshot_fingerprint=fp,
        )
        return snapshot, summary

    def load_active_snapshot(self) -> tuple[PolicySnapshot, ActivePolicySummary, UUID | None]:
        """Load the currently active PolicySnapshot directly from PostgreSQL (process-restart safe)."""
        active_row = self.get_active_version_row()
        if active_row is None:
            snap, summary = self.load_baseline_v1_snapshot_from_db()
            return snap, summary, None

        dept_rows = self._session.execute(
            select(PolicyDepartment)
            .where(PolicyDepartment.policy_version_id == active_row.id)
            .order_by(PolicyDepartment.department_id)
        ).scalars().all()
        field_rows = self._session.execute(
            select(PolicyField)
            .where(PolicyField.policy_version_id == active_row.id)
            .order_by(PolicyField.display_order, PolicyField.field_id)
        ).scalars().all()
        cat_rows = self._session.execute(
            select(PolicyCategory)
            .where(PolicyCategory.policy_version_id == active_row.id)
            .order_by(PolicyCategory.category_id)
        ).scalars().all()
        rule_rows = self._session.execute(
            select(PolicyLocalRule)
            .where(PolicyLocalRule.policy_version_id == active_row.id)
            .order_by(PolicyLocalRule.category_id, PolicyLocalRule.taluka_name)
        ).scalars().all()

        departments = {
            d.department_id: PolicyDepartmentRecord(
                department_id=d.department_id,
                department_name=d.department_name,
                service_scope=d.service_scope,
                jurisdiction_type=d.jurisdiction_type,
                jurisdiction_mapping=d.jurisdiction_mapping,
                contact_email_demo=d.contact_email_demo,
                contact_channel=d.contact_channel,
                mock_webhook_id=d.mock_webhook_id,
                is_real_contact=bool(d.is_real_contact),
                notes=d.notes,
            )
            for d in dept_rows
        }
        fields = {
            f.field_id: DynamicFieldDefinition(
                field_id=f.field_id,
                prompt=f.prompt,
                type=DynamicFieldType(f.field_type),
                required=True,
                minimum=f.minimum_value,
                maximum=f.maximum_value,
                options=tuple(f.enum_options or ()),
            )
            for f in field_rows
        }
        categories = {
            c.category_id: PolicyCategoryRecord(
                category_id=c.category_id,
                category=c.category,
                subcategory=c.subcategory,
                responsible_department_id=c.responsible_department_id,
                responsible_department=c.responsible_department,
                default_assignee=c.default_assignee,
                sla_days=int(c.sla_days),
                sensitive=bool(c.sensitive),
                identity_hiding=bool(c.identity_hiding),
                default_priority=str(c.default_priority),
                auto_resolution_allowed=bool(c.auto_resolution_allowed),
                policy_note=c.policy_note,
                required_field_ids=tuple(str(x) for x in (c.required_field_ids or ())),
                evidence_mode=EvidenceMode(c.evidence_mode),
                supervisor_hours=int(c.supervisor_hours),
                senior_officer_hours=int(c.senior_officer_hours),
            )
            for c in cat_rows
        }
        local_rules = {
            (r.category_id, r.taluka_name): PolicyLocalRuleRecord(
                category_id=r.category_id,
                taluka_name=r.taluka_name,
                department_id=r.department_id,
                sla_days=int(r.sla_days),
                require_review=bool(r.require_review),
            )
            for r in rule_rows
        }
        dept_assignees = {
            d.department_id: f"{d.department_name} - Duty Officer (Demo)"
            for d in departments.values()
        }
        for c in categories.values():
            if c.responsible_department_id in dept_assignees and c.default_assignee:
                dept_assignees[c.responsible_department_id] = c.default_assignee

        snapshot = PolicySnapshot(
            policy_version=active_row.policy_version,
            snapshot_fingerprint=active_row.snapshot_fingerprint,
            departments=departments,
            categories=categories,
            local_rules=local_rules,
            fields=fields,
            department_assignees=dept_assignees,
        )
        activated_at = active_row.activated_at or active_row.created_at or BASELINE_V1_ACTIVATED_AT
        if activated_at.tzinfo is None:
            activated_at = activated_at.replace(tzinfo=UTC)
        summary = ActivePolicySummary(
            policy_version=active_row.policy_version,
            policy_revision=active_row.policy_revision,
            activated_at=activated_at,
            category_count=len(categories),
            department_count=len(departments),
            field_count=len(fields),
            local_rule_count=len(local_rules),
            snapshot_fingerprint=active_row.snapshot_fingerprint,
        )
        return snapshot, summary, active_row.id

    def ensure_v1_version_persisted(self) -> PolicyVersion:
        """Ensure an explicit V1 PolicyVersion row exists when persisting effective policies."""
        existing = self.get_version_row_by_name("V1")
        if existing is not None:
            return existing
        snap, summary = self.load_baseline_v1_snapshot_from_db()
        active_any = self.get_active_version_row() is not None
        return self.persist_snapshot(
            snapshot=snap,
            policy_revision=summary.policy_revision,
            activated_by_user_id=None,
            activated_at=summary.activated_at,
            make_active=not active_any,
        )

    def persist_snapshot(
        self,
        *,
        snapshot: PolicySnapshot,
        policy_revision: str,
        activated_by_user_id: UUID | None,
        activated_at: datetime,
        make_active: bool,
    ) -> PolicyVersion:
        """Insert a validated PolicySnapshot into versioned tables and optionally mark active."""
        if make_active:
            self._session.execute(
                update(PolicyVersion)
                .where(PolicyVersion.is_active.is_(True))
                .values(is_active=False, status="SUPERSEDED")
            )
            self._session.flush()

        ver_row = PolicyVersion(
            policy_version=snapshot.policy_version,
            policy_revision=policy_revision,
            snapshot_fingerprint=snapshot.snapshot_fingerprint,
            status="ACTIVE" if make_active else "SUPERSEDED",
            is_active=make_active,
            department_count=len(snapshot.departments),
            category_count=len(snapshot.categories),
            local_rule_count=len(snapshot.local_rules),
            field_count=len(snapshot.fields),
            activated_by_user_id=activated_by_user_id,
            activated_at=activated_at if make_active else None,
        )
        self._session.add(ver_row)
        self._session.flush()

        for dept in snapshot.departments.values():
            self._session.add(
                PolicyDepartment(
                    policy_version_id=ver_row.id,
                    department_id=dept.department_id,
                    department_name=dept.department_name,
                    service_scope=dept.service_scope,
                    jurisdiction_type=dept.jurisdiction_type,
                    jurisdiction_mapping=dept.jurisdiction_mapping,
                    contact_email_demo=dept.contact_email_demo,
                    contact_channel=dept.contact_channel,
                    mock_webhook_id=dept.mock_webhook_id,
                    is_real_contact=False,
                    notes=dept.notes,
                )
            )
        self._session.flush()

        for idx, field in enumerate(snapshot.fields.values()):
            self._session.add(
                PolicyField(
                    policy_version_id=ver_row.id,
                    field_id=field.field_id,
                    prompt=field.prompt,
                    field_type=field.type.value,
                    minimum_value=field.minimum,
                    maximum_value=field.maximum,
                    enum_options=list(field.options),
                    display_order=idx,
                )
            )
        self._session.flush()

        for cat in snapshot.categories.values():
            self._session.add(
                PolicyCategory(
                    policy_version_id=ver_row.id,
                    category_id=cat.category_id,
                    category=cat.category,
                    subcategory=cat.subcategory,
                    responsible_department_id=cat.responsible_department_id,
                    responsible_department=cat.responsible_department,
                    default_assignee=cat.default_assignee,
                    sla_days=cat.sla_days,
                    sensitive=cat.sensitive,
                    identity_hiding=cat.identity_hiding,
                    default_priority=cat.default_priority,
                    auto_resolution_allowed=cat.auto_resolution_allowed,
                    policy_note=cat.policy_note,
                    required_field_ids=list(cat.required_field_ids),
                    evidence_mode=cat.evidence_mode.value,
                    supervisor_hours=cat.supervisor_hours,
                    senior_officer_hours=cat.senior_officer_hours,
                )
            )
        self._session.flush()

        for rule in snapshot.local_rules.values():
            self._session.add(
                PolicyLocalRule(
                    policy_version_id=ver_row.id,
                    category_id=rule.category_id,
                    taluka_name=rule.taluka_name,
                    department_id=rule.department_id,
                    sla_days=rule.sla_days,
                    require_review=rule.require_review,
                )
            )
        self._session.flush()
        return ver_row

    def sync_live_master_tables_compat(self, snapshot: PolicySnapshot) -> None:
        """Upsert active departments (D001-D028) & categories (C001-C060) into master tables.

        Preserves all historical department/category rows so existing foreign keys
        never break while enabling new IDs to participate natively across all workflows.
        """
        for dept in sorted(snapshot.departments.values(), key=lambda d: d.department_id):
            stmt = pg_insert(Department).values(
                department_id=dept.department_id,
                department_name=dept.department_name,
                service_scope=dept.service_scope,
                jurisdiction_type=dept.jurisdiction_type,
                jurisdiction_mapping=dept.jurisdiction_mapping,
                contact_email_demo=dept.contact_email_demo,
                contact_channel=dept.contact_channel,
                mock_webhook_id=dept.mock_webhook_id,
                is_real_contact=False,
                notes=dept.notes,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[Department.department_id],
                set_={
                    "department_name": stmt.excluded.department_name,
                    "service_scope": stmt.excluded.service_scope,
                    "jurisdiction_type": stmt.excluded.jurisdiction_type,
                    "jurisdiction_mapping": stmt.excluded.jurisdiction_mapping,
                    "contact_email_demo": stmt.excluded.contact_email_demo,
                    "contact_channel": stmt.excluded.contact_channel,
                    "mock_webhook_id": stmt.excluded.mock_webhook_id,
                    "is_real_contact": False,
                    "notes": stmt.excluded.notes,
                },
            )
            self._session.execute(stmt)
        self._session.flush()

        for cat in sorted(snapshot.categories.values(), key=lambda c: c.category_id):
            stmt = pg_insert(GrievanceCategory).values(
                category_id=cat.category_id,
                category=cat.category,
                subcategory=cat.subcategory,
                responsible_department_id=cat.responsible_department_id,
                responsible_department=cat.responsible_department,
                default_assignee=cat.default_assignee,
                sla_days=cat.sla_days,
                sensitive=cat.sensitive,
                identity_hiding=cat.identity_hiding,
                default_priority=cat.default_priority,
                auto_resolution_allowed=cat.auto_resolution_allowed,
                policy_note=cat.policy_note,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[GrievanceCategory.category_id],
                set_={
                    "category": stmt.excluded.category,
                    "subcategory": stmt.excluded.subcategory,
                    "responsible_department_id": stmt.excluded.responsible_department_id,
                    "responsible_department": stmt.excluded.responsible_department,
                    "default_assignee": stmt.excluded.default_assignee,
                    "sla_days": stmt.excluded.sla_days,
                    "sensitive": stmt.excluded.sensitive,
                    "identity_hiding": stmt.excluded.identity_hiding,
                    "default_priority": stmt.excluded.default_priority,
                    "auto_resolution_allowed": stmt.excluded.auto_resolution_allowed,
                    "policy_note": stmt.excluded.policy_note,
                },
            )
            self._session.execute(stmt)
        self._session.flush()

    def list_open_grievances(self) -> list[Grievance]:
        stmt = (
            select(Grievance)
            .where(Grievance.status != "CLOSED")
            .order_by(Grievance.submitted_at.asc(), Grievance.id.asc())
        )
        return list(self._session.execute(stmt).scalars().all())

    def get_grievance_by_id(self, grievance_id: UUID) -> Grievance | None:
        return self._session.execute(
            select(Grievance).where(Grievance.id == grievance_id).limit(1)
        ).scalar_one_or_none()

    def get_effective_policy_row(self, grievance_id: UUID) -> GrievanceEffectivePolicy | None:
        if not self.tables_present():
            return None
        return self._session.execute(
            select(GrievanceEffectivePolicy)
            .where(GrievanceEffectivePolicy.grievance_id == grievance_id)
            .limit(1)
        ).scalar_one_or_none()

    def get_answers_for_grievance(self, grievance_id: UUID) -> dict[str, Any]:
        if not self.tables_present():
            return {}
        rows = self._session.execute(
            select(GrievanceFieldAnswer).where(GrievanceFieldAnswer.grievance_id == grievance_id)
        ).scalars().all()
        return {row.field_id: row.answer_value for row in rows}

    def upsert_grievance_answers(
        self,
        *,
        grievance_id: UUID,
        answers: dict[str, Any],
        policy_version: str,
        invalid_codes_by_field: dict[str, str],
        updated_by_user_id: UUID | None,
    ) -> None:
        for field_id, val in answers.items():
            is_valid = field_id not in invalid_codes_by_field
            v_code = invalid_codes_by_field.get(field_id)
            stmt = pg_insert(GrievanceFieldAnswer).values(
                grievance_id=grievance_id,
                field_id=field_id,
                answer_value=val,
                submitted_policy_version=policy_version,
                is_valid=is_valid,
                validation_code=v_code,
                updated_by_user_id=updated_by_user_id,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[
                    GrievanceFieldAnswer.grievance_id,
                    GrievanceFieldAnswer.field_id,
                ],
                set_={
                    "answer_value": stmt.excluded.answer_value,
                    "submitted_policy_version": stmt.excluded.submitted_policy_version,
                    "is_valid": stmt.excluded.is_valid,
                    "validation_code": stmt.excluded.validation_code,
                    "updated_by_user_id": stmt.excluded.updated_by_user_id,
                },
            )
            self._session.execute(stmt)
        self._session.flush()

    def update_answer_validity_flags(
        self,
        *,
        grievance_id: UUID,
        invalid_codes_by_field: dict[str, str],
    ) -> None:
        rows = self._session.execute(
            select(GrievanceFieldAnswer).where(GrievanceFieldAnswer.grievance_id == grievance_id)
        ).scalars().all()
        for row in rows:
            if row.field_id in invalid_codes_by_field:
                row.is_valid = False
                row.validation_code = invalid_codes_by_field[row.field_id]
            else:
                row.is_valid = True
                row.validation_code = None
        self._session.flush()

    def upsert_effective_policy(
        self,
        *,
        grievance_id: UUID,
        policy_version_id: UUID,
        effective: EffectivePolicy,
    ) -> None:
        assert effective.original_submitted_at is not None
        assert effective.original_deadline is not None
        assert effective.effective_deadline is not None
        invalid_json = [issue.model_dump(mode="json") for issue in effective.invalid_fields]
        stmt = pg_insert(GrievanceEffectivePolicy).values(
            grievance_id=grievance_id,
            policy_version_id=policy_version_id,
            policy_version=effective.policy_version,
            policy_revision=effective.policy_revision,
            effective_department_id=effective.effective_department_id,
            effective_department_name=effective.effective_department_name,
            effective_assignee=effective.effective_assignee,
            mock_webhook_id=effective.mock_webhook_id,
            effective_sla_days=effective.effective_sla_days,
            original_submitted_at=effective.original_submitted_at,
            original_deadline=effective.original_deadline,
            effective_deadline=effective.effective_deadline,
            local_rule_applied=effective.local_rule_applied,
            sensitive=effective.sensitive,
            identity_hiding=effective.identity_hiding,
            identity_protected=effective.identity_protected,
            master_auto_resolution_allowed=effective.master_auto_resolution_allowed,
            human_review_required=effective.human_review_required,
            auto_resolution_eligible=effective.auto_resolution_eligible,
            review_reasons=list(effective.review_reasons),
            missing_fields=list(effective.missing_fields),
            invalid_fields=invalid_json,
            requires_follow_up=effective.requires_follow_up,
            evidence_mode=effective.evidence_mode.value,
            supervisor_hours=effective.supervisor_hours,
            senior_officer_hours=effective.senior_officer_hours,
            resolved_at=effective.resolved_at,
            version=1,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[GrievanceEffectivePolicy.grievance_id],
            set_={
                "policy_version_id": stmt.excluded.policy_version_id,
                "policy_version": stmt.excluded.policy_version,
                "policy_revision": stmt.excluded.policy_revision,
                "effective_department_id": stmt.excluded.effective_department_id,
                "effective_department_name": stmt.excluded.effective_department_name,
                "effective_assignee": stmt.excluded.effective_assignee,
                "mock_webhook_id": stmt.excluded.mock_webhook_id,
                "effective_sla_days": stmt.excluded.effective_sla_days,
                "effective_deadline": stmt.excluded.effective_deadline,
                "local_rule_applied": stmt.excluded.local_rule_applied,
                "sensitive": stmt.excluded.sensitive,
                "identity_hiding": stmt.excluded.identity_hiding,
                "identity_protected": stmt.excluded.identity_protected,
                "master_auto_resolution_allowed": stmt.excluded.master_auto_resolution_allowed,
                "human_review_required": stmt.excluded.human_review_required,
                "auto_resolution_eligible": stmt.excluded.auto_resolution_eligible,
                "review_reasons": stmt.excluded.review_reasons,
                "missing_fields": stmt.excluded.missing_fields,
                "invalid_fields": stmt.excluded.invalid_fields,
                "requires_follow_up": stmt.excluded.requires_follow_up,
                "evidence_mode": stmt.excluded.evidence_mode,
                "supervisor_hours": stmt.excluded.supervisor_hours,
                "senior_officer_hours": stmt.excluded.senior_officer_hours,
                "resolved_at": stmt.excluded.resolved_at,
                "version": GrievanceEffectivePolicy.version + 1,
            },
        )
        self._session.execute(stmt)
        self._session.flush()

    def reroute_open_grievance_safely(
        self,
        *,
        grievance: Grievance,
        new_department_id: str,
        effective_sla_days: int,
        actor_user_id: UUID | None,
        now_utc: datetime,
    ) -> None:
        """Update grievance department_id, close obsolete assignments, and record ROUTED event."""
        prev_status = grievance.status
        new_status = prev_status

        # End any active assignment belonging to an obsolete department without touching 007 constraints
        active_assignments = self._session.execute(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == grievance.id,
                GrievanceAssignment.is_active.is_(True),
            )
        ).scalars().all()
        for asgn in active_assignments:
            if asgn.department_id != new_department_id:
                asgn.is_active = False
                asgn.ended_at = max(now_utc, asgn.assigned_at)
                asgn.ended_by_membership_id = asgn.assigned_by_membership_id
                asgn.end_reason = "POLICY_REROUTED_TO_NEW_DEPARTMENT"
                if prev_status in {"ASSIGNED", "IN_PROGRESS"}:
                    new_status = "SUBMITTED"

        grievance.department_id = new_department_id
        grievance.status = new_status
        grievance.version = int(grievance.version) + 1
        self._session.flush()

        # Append valid ROUTED timeline event (satisfies 006 is_valid_grievance_event_metadata)
        max_seq = self._session.execute(
            select(func.coalesce(func.max(GrievanceEvent.event_sequence), 0)).where(
                GrievanceEvent.grievance_id == grievance.id
            )
        ).scalar_one()
        self._session.add(
            GrievanceEvent(
                grievance_id=grievance.id,
                event_type="ROUTED",
                previous_status=prev_status,
                new_status=new_status,
                actor_type="ADMIN" if actor_user_id is not None else "SYSTEM",
                actor_user_id=actor_user_id,
                event_sequence=int(max_seq) + 1,
                citizen_visible=True,
                metadata_json={
                    "category_id": grievance.category_id,
                    "department_id": new_department_id,
                    "priority": grievance.priority,
                    "sla_days": int(effective_sla_days),
                },
            )
        )
        self._session.flush()

    def record_policy_history_event(
        self,
        *,
        event: GrievancePolicyChangedEvent,
        previous_deadline: datetime | None,
    ) -> bool:
        """Append idempotent history entry (returns True if newly inserted, False if duplicate)."""
        assert event.effective_deadline is not None
        stmt = (
            pg_insert(GrievancePolicyHistory)
            .values(
                event_id=event.event_id,
                grievance_id=event.grievance_id,
                previous_policy_version=event.previous_policy_version,
                policy_version=event.policy_version,
                previous_policy_revision=event.previous_policy_revision,
                policy_revision=event.policy_revision,
                previous_department_id=event.previous_department_id,
                effective_department_id=event.effective_department_id,
                previous_deadline=previous_deadline,
                effective_deadline=event.effective_deadline,
                routing_changed=event.routing_changed,
                deadline_changed=event.deadline_changed,
                review_changed=event.review_changed,
                follow_up_required=event.follow_up_required,
                evidence_mode=event.evidence_mode.value,
                supervisor_hours=event.supervisor_hours,
                senior_officer_hours=event.senior_officer_hours,
                occurred_at=event.occurred_at,
            )
            .on_conflict_do_nothing(index_elements=[GrievancePolicyHistory.event_id])
            .returning(GrievancePolicyHistory.event_id)
        )
        inserted_event_id = self._session.execute(stmt).scalar_one_or_none()
        self._session.flush()
        return inserted_event_id is not None

    def enqueue_reconciliation_deliveries(
        self,
        *,
        event: GrievancePolicyChangedEvent,
        intents: list[tuple[str, str]],
        registered_consumers: frozenset[str] = frozenset(),
    ) -> int:
        """Persist durable idempotent reconciliation delivery intents inside the activation tx."""
        if not intents:
            return 0
        payload_json = event.model_dump(mode="json")
        inserted = 0
        for consumer_name, idem_key in intents:
            initial_status = (
                "PENDING" if consumer_name in registered_consumers else "AWAITING_CONSUMER"
            )
            stmt = (
                pg_insert(PolicyReconciliationDelivery)
                .values(
                    history_event_id=event.event_id,
                    grievance_id=event.grievance_id,
                    consumer_name=consumer_name,
                    idempotency_key=idem_key,
                    delivery_status=initial_status,
                    attempt_count=0,
                    max_attempts=5,
                    payload=payload_json,
                )
                .on_conflict_do_nothing(
                    index_elements=[PolicyReconciliationDelivery.idempotency_key]
                )
                .returning(PolicyReconciliationDelivery.id)
            )
            inserted_id = self._session.execute(stmt).scalar_one_or_none()
            if inserted_id is not None:
                inserted += 1
        self._session.flush()
        return inserted

    def list_reconciliation_deliveries_for_grievance(
        self, grievance_id: UUID
    ) -> list[PolicyReconciliationDelivery]:
        stmt = (
            select(PolicyReconciliationDelivery)
            .where(PolicyReconciliationDelivery.grievance_id == grievance_id)
            .order_by(
                PolicyReconciliationDelivery.created_at.asc(),
                PolicyReconciliationDelivery.consumer_name.asc(),
            )
        )
        return list(self._session.execute(stmt).scalars().all())

    def record_activation_event(
        self,
        *,
        policy_version_id: UUID | None,
        policy_version: str,
        policy_revision: str,
        previous_version: str | None,
        previous_revision: str | None,
        snapshot_fingerprint: str,
        event_status: str,
        actor_user_id: UUID | None,
        affected_open_cases: int = 0,
        routing_changes: int = 0,
        deadline_changes: int = 0,
        follow_ups_required: int = 0,
        review_changes: int = 0,
        details: dict[str, Any] | None = None,
    ) -> PolicyActivationEvent:
        ev = PolicyActivationEvent(
            policy_version_id=policy_version_id,
            policy_version=policy_version,
            policy_revision=policy_revision,
            previous_version=previous_version,
            previous_revision=previous_revision,
            snapshot_fingerprint=snapshot_fingerprint,
            event_status=event_status,
            actor_user_id=actor_user_id,
            affected_open_cases=affected_open_cases,
            routing_changes=routing_changes,
            deadline_changes=deadline_changes,
            follow_ups_required=follow_ups_required,
            review_changes=review_changes,
            details=details or {},
        )
        self._session.add(ev)
        self._session.flush()
        return ev

    def list_activation_history(self, *, limit: int = 50) -> list[PolicyActivationEvent]:
        if not self.tables_present():
            return []
        stmt = (
            select(PolicyActivationEvent)
            .order_by(PolicyActivationEvent.occurred_at.desc(), PolicyActivationEvent.id.desc())
            .limit(max(1, min(limit, 200)))
        )
        return list(self._session.execute(stmt).scalars().all())
