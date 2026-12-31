"""Data-access layer for District Administrator governance, staff, analytics, and audits."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import math
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.admin_audit import AdminAuditEvent
from ..models.ai_audit import AIExecutionEvent, AIExecutionRun
from ..models.category import GrievanceCategory
from ..models.citizen_followup import CitizenFollowup
from ..models.department import Department
from ..models.department_coordination import GrievanceDepartmentTask
from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_attachment import GrievanceAttachment
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_feedback import GrievanceReopening
from ..models.grievance_workflow import (
    GrievanceAssignment,
    GrievanceResolution,
    GrievanceWorkflowAudit,
)
from ..models.live_policy import GrievanceEffectivePolicy
from ..models.notification import NotificationDelivery, NotificationOutbox
from ..models.profile import Profile
from .grievance_policy_helpers import is_column_missing_error, is_table_missing_error

OPEN_STATUSES = frozenset({"SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED"})
PENDING_STATUSES = frozenset({"SUBMITTED", "ASSIGNED", "REOPENED"})
CLOSED_STATUSES = frozenset({"RESOLVED", "CLOSED"})
INCOMPLETE_TASK_STATUSES = ("READY", "BLOCKED", "IN_PROGRESS", "ESCALATED_LOOP_BLOCKED")


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _supports_for_update(session: Session) -> bool:
    bind = session.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _total_pages(total_items: int, page_size: int) -> int:
    return max(1, math.ceil(total_items / page_size)) if page_size > 0 else 1


class AdminRepository:
    """Repository providing authoritative district-wide aggregations and atomic admin writes."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    def get_profile(self, user_id: UUID, *, for_update: bool = False) -> Profile | None:
        stmt = select(Profile).where(Profile.id == user_id)
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        return self._session.execute(stmt).scalar_one_or_none()

    def get_department(self, department_id: str) -> Department | None:
        return self._session.execute(
            select(Department).where(Department.department_id == department_id)
        ).scalar_one_or_none()

    def get_membership(
        self, membership_id: UUID, *, for_update: bool = False
    ) -> DepartmentMembership | None:
        stmt = select(DepartmentMembership).where(DepartmentMembership.id == membership_id)
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        return self._session.execute(stmt).scalar_one_or_none()

    def get_membership_by_user_department(
        self, user_id: UUID, department_id: str
    ) -> DepartmentMembership | None:
        return self._session.execute(
            select(DepartmentMembership).where(
                DepartmentMembership.user_id == user_id,
                DepartmentMembership.department_id == department_id,
            )
        ).scalar_one_or_none()

    def list_memberships_for_user(
        self, user_id: UUID, *, for_update: bool = False
    ) -> list[DepartmentMembership]:
        stmt = (
            select(DepartmentMembership)
            .where(DepartmentMembership.user_id == user_id)
            .order_by(
                DepartmentMembership.department_id.asc(),
                DepartmentMembership.created_at.asc(),
            )
        )
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        return list(self._session.execute(stmt).scalars())

    def count_incomplete_e03_tasks_for_user(
        self,
        user_id: UUID,
        *,
        department_id: str | None = None,
        for_update: bool = False,
    ) -> dict[str, int]:
        """Count incomplete E03 departmental tasks owned by user_id (optionally scoped to department_id).

        Uses the authoritative current owner:
          - If responsible_owner_user_id is set (e.g. loop-locked / senior-assigned),
            uses (responsible_owner_user_id, COALESCE(responsible_department_id, department_id)).
          - Otherwise uses (owner_user_id, department_id).
        """
        effective_owner = func.coalesce(
            GrievanceDepartmentTask.responsible_owner_user_id,
            GrievanceDepartmentTask.owner_user_id,
        )
        effective_dept = func.coalesce(
            GrievanceDepartmentTask.responsible_department_id,
            GrievanceDepartmentTask.department_id,
        )
        stmt = select(GrievanceDepartmentTask.status).where(
            GrievanceDepartmentTask.status.in_(INCOMPLETE_TASK_STATUSES),
            effective_owner == user_id,
        )
        if department_id is not None:
            stmt = stmt.where(effective_dept == department_id)
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        try:
            with self._session.begin_nested():
                rows = self._session.execute(stmt).scalars().all()
                counts: dict[str, int] = defaultdict(int)
                for st in rows:
                    counts[str(st)] += 1
                return dict(counts)
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return {}
            raise

    def count_active_escalations_for_user(
        self,
        user_id: UUID,
        *,
        department_id: str | None = None,
    ) -> int:
        """Integration boundary for Raj's E07 escalation ownership checks.

        Returns 0 cleanly when E07 escalation tables are not yet present in the schema.
        """
        del user_id, department_id
        return 0

    def count_active_admins(self) -> int:
        return int(
            self._session.execute(
                select(func.count(Profile.id)).where(
                    Profile.platform_role == "ADMIN",
                    Profile.is_active.is_(True),
                )
            ).scalar_one()
        )

    def count_active_open_assignments_for_membership(self, membership_id: UUID) -> int:
        return int(
            self._session.execute(
                select(func.count(GrievanceAssignment.id))
                .join(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
                .where(
                    GrievanceAssignment.officer_membership_id == membership_id,
                    GrievanceAssignment.is_active.is_(True),
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                )
            ).scalar_one()
        )

    def count_active_open_assignments_for_user(self, user_id: UUID) -> int:
        return int(
            self._session.execute(
                select(func.count(GrievanceAssignment.id))
                .join(
                    DepartmentMembership,
                    DepartmentMembership.id == GrievanceAssignment.officer_membership_id,
                )
                .join(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
                .where(
                    DepartmentMembership.user_id == user_id,
                    GrievanceAssignment.is_active.is_(True),
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                )
            ).scalar_one()
        )

    def get_department_map(self) -> dict[str, Department]:
        rows = self._session.execute(select(Department)).scalars().all()
        return {row.department_id: row for row in rows}

    def get_category_map(self) -> dict[str, GrievanceCategory]:
        rows = self._session.execute(select(GrievanceCategory)).scalars().all()
        return {row.category_id: row for row in rows}

    def get_profile_map(self, user_ids: set[UUID]) -> dict[UUID, Profile]:
        if not user_ids:
            return {}
        rows = self._session.execute(
            select(Profile).where(Profile.id.in_(list(user_ids)))
        ).scalars().all()
        return {row.id: row for row in rows}

    def get_active_assignments_map(
        self, grievance_ids: list[UUID]
    ) -> dict[UUID, tuple[GrievanceAssignment, DepartmentMembership, Profile | None]]:
        if not grievance_ids:
            return {}
        stmt = (
            select(GrievanceAssignment, DepartmentMembership, Profile)
            .join(
                DepartmentMembership,
                DepartmentMembership.id == GrievanceAssignment.officer_membership_id,
            )
            .outerjoin(Profile, Profile.id == DepartmentMembership.user_id)
            .where(
                GrievanceAssignment.grievance_id.in_(grievance_ids),
                GrievanceAssignment.is_active.is_(True),
            )
        )
        result: dict[UUID, tuple[GrievanceAssignment, DepartmentMembership, Profile | None]] = {}
        for assign, membership, profile in self._session.execute(stmt).all():
            result[assign.grievance_id] = (assign, membership, profile)
        return result

    def get_effective_policy(self, grievance_id: UUID) -> GrievanceEffectivePolicy | None:
        try:
            with self._session.begin_nested():
                return self._session.execute(
                    select(GrievanceEffectivePolicy).where(
                        GrievanceEffectivePolicy.grievance_id == grievance_id
                    )
                ).scalar_one_or_none()
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return None
            raise

    def get_effective_policy_map(
        self, grievance_ids: list[UUID]
    ) -> dict[UUID, GrievanceEffectivePolicy]:
        if not grievance_ids:
            return {}
        try:
            with self._session.begin_nested():
                rows = self._session.execute(
                    select(GrievanceEffectivePolicy).where(
                        GrievanceEffectivePolicy.grievance_id.in_(grievance_ids)
                    )
                ).scalars().all()
                return {row.grievance_id: row for row in rows}
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return {}
            raise

    def get_effective_policy_version_map(self, grievance_ids: list[UUID]) -> dict[UUID, str]:
        if not grievance_ids:
            return {}
        try:
            with self._session.begin_nested():
                rows = self._session.execute(
                    select(
                        GrievanceEffectivePolicy.grievance_id,
                        GrievanceEffectivePolicy.policy_version,
                    ).where(GrievanceEffectivePolicy.grievance_id.in_(grievance_ids))
                ).all()
                return {gid: ver for gid, ver in rows}
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return {}
            raise

    def list_all_grievances_raw(self) -> list[Grievance]:
        return list(
            self._session.execute(
                select(Grievance).order_by(Grievance.submitted_at.desc(), Grievance.id.desc())
            ).scalars()
        )

    def get_dashboard_aggregates(self, *, now: datetime) -> dict[str, Any]:
        due_soon_cutoff = now + timedelta(hours=24)
        total_grievances = int(
            self._session.execute(select(func.count(Grievance.id))).scalar_one()
        )
        status_rows = self._session.execute(
            select(Grievance.status, func.count(Grievance.id)).group_by(Grievance.status)
        ).all()
        status_counts = {str(st): int(cnt) for st, cnt in status_rows}
        pending_action = sum(status_counts.get(s, 0) for s in PENDING_STATUSES)
        in_progress = status_counts.get("IN_PROGRESS", 0)
        resolved_closed = sum(status_counts.get(s, 0) for s in CLOSED_STATUSES)

        overdue_grievances = int(
            self._session.execute(
                select(func.count(Grievance.id)).where(
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                    Grievance.sla_due_at < now,
                )
            ).scalar_one()
        )
        due_soon = int(
            self._session.execute(
                select(func.count(Grievance.id)).where(
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                    Grievance.sla_due_at >= now,
                    Grievance.sla_due_at <= due_soon_cutoff,
                )
            ).scalar_one()
        )
        escalated_cases = int(
            self._session.execute(
                select(func.count(Grievance.id)).where(
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                    or_(
                        Grievance.sla_due_at < now,
                        Grievance.status == "REOPENED",
                        Grievance.priority == "CRITICAL",
                    ),
                )
            ).scalar_one()
        )
        awaiting_human_review = int(
            self._session.execute(
                select(func.count(Grievance.id))
                .outerjoin(
                    GrievanceCategory,
                    GrievanceCategory.category_id == Grievance.category_id,
                )
                .where(
                    Grievance.status.in_(tuple(OPEN_STATUSES)),
                    or_(
                        Grievance.is_sensitive.is_(True),
                        Grievance.identity_hiding.is_(True),
                        Grievance.auto_resolution_allowed.is_(False),
                        GrievanceCategory.sensitive.is_(True),
                        GrievanceCategory.identity_hiding.is_(True),
                    ),
                )
            ).scalar_one()
        )
        active_staff = int(
            self._session.execute(
                select(func.count(Profile.id)).where(
                    Profile.platform_role == "STAFF",
                    Profile.is_active.is_(True),
                )
            ).scalar_one()
        )

        within_sla = max(0, total_grievances - overdue_grievances - due_soon)
        compliance_pct = (
            round(((total_grievances - overdue_grievances) / total_grievances) * 100.0, 1)
            if total_grievances > 0
            else 100.0
        )

        return {
            "kpis": {
                "total_grievances": total_grievances,
                "pending_action": pending_action,
                "in_progress": in_progress,
                "resolved_closed": resolved_closed,
                "overdue_grievances": overdue_grievances,
                "escalated_cases": escalated_cases,
                "awaiting_human_review": awaiting_human_review,
                "active_staff": active_staff,
            },
            "sla_overview": {
                "within_sla": within_sla,
                "due_soon": due_soon,
                "overdue": overdue_grievances,
                "escalated": escalated_cases,
                "compliance_percentage": compliance_pct,
            },
            "status_counts": status_counts,
        }

    def list_department_performance(self, *, now: datetime) -> list[dict[str, Any]]:
        departments = list(
            self._session.execute(
                select(Department).order_by(Department.department_name.asc())
            ).scalars()
        )
        grievances = self._session.execute(
            select(
                Grievance.department_id,
                Grievance.status,
                Grievance.sla_due_at,
            )
        ).all()
        memberships = self._session.execute(
            select(
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
                DepartmentMembership.is_active,
                Profile.is_active,
                Profile.platform_role,
            ).join(Profile, Profile.id == DepartmentMembership.user_id)
        ).all()

        stats: dict[str, dict[str, int]] = defaultdict(
            lambda: {
                "total": 0,
                "pending": 0,
                "in_progress": 0,
                "resolved": 0,
                "overdue": 0,
                "reopened": 0,
                "officers": 0,
                "supervisors": 0,
            }
        )
        for dept_id, status, sla_due_at in grievances:
            bucket = stats[dept_id]
            bucket["total"] += 1
            if status in PENDING_STATUSES:
                bucket["pending"] += 1
            if status == "IN_PROGRESS":
                bucket["in_progress"] += 1
            if status in CLOSED_STATUSES:
                bucket["resolved"] += 1
            if status == "REOPENED":
                bucket["reopened"] += 1
            due = _ensure_utc(sla_due_at)
            if status in OPEN_STATUSES and due is not None and due < now:
                bucket["overdue"] += 1

        for dept_id, role, mem_active, prof_active, plat_role in memberships:
            if not (mem_active and prof_active and plat_role == "STAFF"):
                continue
            if role == "OFFICER":
                stats[dept_id]["officers"] += 1
            elif role == "SUPERVISOR":
                stats[dept_id]["supervisors"] += 1

        results: list[dict[str, Any]] = []
        for dept in departments:
            s = stats[dept.department_id]
            total = s["total"]
            compliance = (
                round(((total - s["overdue"]) / total) * 100.0, 1) if total > 0 else 100.0
            )
            results.append(
                {
                    "department_id": dept.department_id,
                    "department_name": dept.department_name,
                    "jurisdiction_type": dept.jurisdiction_type,
                    "total_grievances": total,
                    "pending_count": s["pending"],
                    "in_progress_count": s["in_progress"],
                    "resolved_closed_count": s["resolved"],
                    "overdue_count": s["overdue"],
                    "reopened_count": s["reopened"],
                    "compliance_percentage": compliance,
                    "active_officers": s["officers"],
                    "active_supervisors": s["supervisors"],
                }
            )
        return results

    def list_officer_workloads(
        self,
        *,
        now: datetime,
        department_id: str | None = None,
    ) -> list[dict[str, Any]]:
        stmt = (
            select(DepartmentMembership, Profile, Department)
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .join(Department, Department.department_id == DepartmentMembership.department_id)
            .where(
                DepartmentMembership.department_role == "OFFICER",
                DepartmentMembership.is_active.is_(True),
                Profile.platform_role == "STAFF",
                Profile.is_active.is_(True),
            )
            .order_by(Department.department_name.asc(), Profile.display_name.asc())
        )
        if department_id:
            stmt = stmt.where(DepartmentMembership.department_id == department_id)
        rows = self._session.execute(stmt).all()
        if not rows:
            return []

        mem_ids = [mem.id for mem, _, _ in rows]
        assign_rows = self._session.execute(
            select(
                GrievanceAssignment.officer_membership_id,
                GrievanceAssignment.is_active,
                Grievance.status,
                Grievance.sla_due_at,
            )
            .join(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
            .where(GrievanceAssignment.officer_membership_id.in_(mem_ids))
        ).all()

        counts: dict[UUID, dict[str, int]] = defaultdict(
            lambda: {"active": 0, "pending": 0, "in_progress": 0, "overdue": 0, "resolved": 0}
        )
        for mem_id, is_active, status, sla_due_at in assign_rows:
            bucket = counts[mem_id]
            if status in CLOSED_STATUSES:
                bucket["resolved"] += 1
            elif is_active and status in OPEN_STATUSES:
                bucket["active"] += 1
                if status in PENDING_STATUSES:
                    bucket["pending"] += 1
                if status == "IN_PROGRESS":
                    bucket["in_progress"] += 1
                due = _ensure_utc(sla_due_at)
                if due is not None and due < now:
                    bucket["overdue"] += 1

        output: list[dict[str, Any]] = []
        for mem, prof, dept in rows:
            c = counts[mem.id]
            output.append(
                {
                    "membership_id": mem.id,
                    "user_id": prof.id,
                    "display_name": (prof.display_name or "").strip() or "Department Officer",
                    "department_id": dept.department_id,
                    "department_name": dept.department_name,
                    "department_role": mem.department_role,
                    "active_count": c["active"],
                    "pending_count": c["pending"],
                    "in_progress_count": c["in_progress"],
                    "overdue_count": c["overdue"],
                    "resolved_count": c["resolved"],
                }
            )
        output.sort(key=lambda item: (item["active_count"], item["overdue_count"], item["display_name"]))
        return output

    def list_staff_profiles(
        self,
        *,
        now: datetime,
        page: int,
        page_size: int,
        search: str | None = None,
        department_id: str | None = None,
        role: str | None = None,
        is_active: bool | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        profiles = list(
            self._session.execute(
                select(Profile).order_by(Profile.created_at.desc(), Profile.id.asc())
            ).scalars()
        )
        dept_map = self.get_department_map()
        all_memberships = list(
            self._session.execute(
                select(DepartmentMembership).order_by(
                    DepartmentMembership.department_id.asc(),
                    DepartmentMembership.created_at.asc(),
                )
            ).scalars()
        )
        memberships_by_user: dict[UUID, list[DepartmentMembership]] = defaultdict(list)
        for mem in all_memberships:
            memberships_by_user[mem.user_id].append(mem)

        assign_rows = self._session.execute(
            select(
                GrievanceAssignment.officer_membership_id,
                GrievanceAssignment.is_active,
                Grievance.status,
                Grievance.sla_due_at,
            ).join(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
        ).all()
        mem_active_counts: dict[UUID, int] = defaultdict(int)
        mem_stats: dict[UUID, dict[str, int]] = defaultdict(
            lambda: {"assigned": 0, "pending": 0, "in_progress": 0, "resolved": 0, "overdue": 0}
        )
        for mem_id, active_flag, status, sla_due_at in assign_rows:
            s = mem_stats[mem_id]
            if status in CLOSED_STATUSES:
                s["resolved"] += 1
            elif active_flag and status in OPEN_STATUSES:
                s["assigned"] += 1
                mem_active_counts[mem_id] += 1
                if status in PENDING_STATUSES:
                    s["pending"] += 1
                if status == "IN_PROGRESS":
                    s["in_progress"] += 1
                due = _ensure_utc(sla_due_at)
                if due is not None and due < now:
                    s["overdue"] += 1

        q = search.strip().casefold() if search and search.strip() else None
        norm_role = role.strip().upper() if role and role.strip() else None

        filtered: list[dict[str, Any]] = []
        for prof in profiles:
            mems = memberships_by_user.get(prof.id, [])
            if is_active is not None and prof.is_active != is_active:
                continue
            if department_id and not any(m.department_id == department_id for m in mems):
                continue
            if norm_role:
                if norm_role in {"CITIZEN", "STAFF", "ADMIN"}:
                    if prof.platform_role != norm_role:
                        continue
                elif norm_role in {"OFFICER", "SUPERVISOR"}:
                    if not any(m.department_role == norm_role and m.is_active for m in mems):
                        continue
            if q:
                name_match = (prof.display_name or "").casefold().find(q) >= 0
                id_match = str(prof.id).casefold().find(q) >= 0
                dept_match = any(m.department_id.casefold().find(q) >= 0 for m in mems)
                if not (name_match or id_match or dept_match):
                    continue

            agg = {"assigned": 0, "pending": 0, "in_progress": 0, "resolved": 0, "overdue": 0}
            mem_payloads: list[dict[str, Any]] = []
            for mem in mems:
                ms = mem_stats[mem.id]
                for key in agg:
                    agg[key] += ms[key]
                dept = dept_map.get(mem.department_id)
                mem_payloads.append(
                    {
                        "membership_id": mem.id,
                        "department_id": mem.department_id,
                        "department_name": dept.department_name if dept else None,
                        "department_role": mem.department_role,
                        "is_active": mem.is_active,
                        "active_assigned_count": mem_active_counts[mem.id],
                        "created_at": _ensure_utc(mem.created_at),
                        "updated_at": _ensure_utc(mem.updated_at),
                    }
                )

            filtered.append(
                {
                    "user_id": prof.id,
                    "display_name": prof.display_name,
                    "platform_role": prof.platform_role,
                    "preferred_language": prof.preferred_language,
                    "taluka_name": prof.taluka_name,
                    "is_active": prof.is_active,
                    "memberships": tuple(mem_payloads),
                    "assigned_grievances": agg["assigned"],
                    "pending_grievances": agg["pending"],
                    "in_progress_grievances": agg["in_progress"],
                    "resolved_grievances": agg["resolved"],
                    "overdue_grievances": agg["overdue"],
                    "created_at": _ensure_utc(prof.created_at),
                    "updated_at": _ensure_utc(prof.updated_at),
                }
            )

        total = len(filtered)
        start = (page - 1) * page_size
        end = start + page_size
        return filtered[start:end], total

    def list_workload_items_for_user(
        self, user_id: UUID, *, now: datetime, limit: int = 50
    ) -> list[dict[str, Any]]:
        rows = self._session.execute(
            select(GrievanceAssignment, Grievance)
            .join(
                DepartmentMembership,
                DepartmentMembership.id == GrievanceAssignment.officer_membership_id,
            )
            .join(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
            .where(DepartmentMembership.user_id == user_id)
            .order_by(GrievanceAssignment.is_active.desc(), Grievance.sla_due_at.asc())
            .limit(limit)
        ).all()
        items: list[dict[str, Any]] = []
        for assign, griev in rows:
            due = _ensure_utc(griev.sla_due_at)
            is_overdue = bool(
                griev.status in OPEN_STATUSES and due is not None and due < now
            )
            masked = bool(griev.is_sensitive or griev.identity_hiding)
            items.append(
                {
                    "grievance_id": griev.id,
                    "tracking_number": griev.tracking_number,
                    "title": (
                        "Sensitive grievance (details protected)"
                        if masked
                        else griev.title
                    ),
                    "department_id": griev.department_id,
                    "status": griev.status,
                    "priority": griev.priority,
                    "sla_due_at": due,
                    "is_overdue": is_overdue,
                    "assigned_at": _ensure_utc(assign.assigned_at),
                }
            )
        return items

    def get_grievance(self, grievance_id: UUID, *, for_update: bool = False) -> Grievance | None:
        stmt = select(Grievance).where(Grievance.id == grievance_id)
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        return self._session.execute(stmt).scalar_one_or_none()

    def get_active_assignment_for_grievance(
        self, grievance_id: UUID, *, for_update: bool = False
    ) -> GrievanceAssignment | None:
        stmt = select(GrievanceAssignment).where(
            GrievanceAssignment.grievance_id == grievance_id,
            GrievanceAssignment.is_active.is_(True),
        )
        if for_update and _supports_for_update(self._session):
            stmt = stmt.with_for_update()
        return self._session.execute(stmt).scalar_one_or_none()

    def get_next_event_sequence(self, grievance_id: UUID) -> int:
        current = self._session.execute(
            select(func.max(GrievanceEvent.event_sequence)).where(
                GrievanceEvent.grievance_id == grievance_id
            )
        ).scalar_one()
        return int(current or 0) + 1

    def list_grievance_events(self, grievance_id: UUID) -> list[GrievanceEvent]:
        return list(
            self._session.execute(
                select(GrievanceEvent)
                .where(GrievanceEvent.grievance_id == grievance_id)
                .order_by(GrievanceEvent.event_sequence.asc())
            ).scalars()
        )

    def list_grievance_assignments(
        self, grievance_id: UUID | None = None, *, limit: int = 50
    ) -> list[GrievanceAssignment]:
        stmt = select(GrievanceAssignment)
        if grievance_id is not None:
            stmt = stmt.where(GrievanceAssignment.grievance_id == grievance_id).order_by(
                GrievanceAssignment.assigned_at.desc(), GrievanceAssignment.id.desc()
            )
        else:
            stmt = stmt.order_by(
                GrievanceAssignment.assigned_at.desc(), GrievanceAssignment.id.desc()
            ).limit(limit)
        return list(self._session.execute(stmt).scalars())

    def list_grievance_resolutions(self, grievance_id: UUID) -> list[GrievanceResolution]:
        try:
            with self._session.begin_nested():
                return list(
                    self._session.execute(
                        select(GrievanceResolution)
                        .where(GrievanceResolution.grievance_id == grievance_id)
                        .order_by(GrievanceResolution.resolution_cycle.desc())
                    ).scalars()
                )
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return []
            raise

    def list_grievance_reopenings(self, grievance_id: UUID) -> list[GrievanceReopening]:
        try:
            with self._session.begin_nested():
                return list(
                    self._session.execute(
                        select(GrievanceReopening)
                        .where(GrievanceReopening.grievance_id == grievance_id)
                        .order_by(GrievanceReopening.resolution_cycle.desc())
                    ).scalars()
                )
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return []
            raise

    def list_tasks(
        self,
        *,
        grievance_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[GrievanceDepartmentTask], int, int, int, bool]:
        try:
            with self._session.begin_nested():
                stmt = select(GrievanceDepartmentTask)
                count_stmt = select(func.count(GrievanceDepartmentTask.id))
                if grievance_id is not None:
                    stmt = stmt.where(GrievanceDepartmentTask.grievance_id == grievance_id)
                    count_stmt = count_stmt.where(
                        GrievanceDepartmentTask.grievance_id == grievance_id
                    )
                total = int(self._session.execute(count_stmt).scalar_one())
                blocked = int(
                    self._session.execute(
                        select(func.count(GrievanceDepartmentTask.id)).where(
                            GrievanceDepartmentTask.status.in_(
                                ("BLOCKED", "ESCALATED_LOOP_BLOCKED")
                            )
                        )
                    ).scalar_one()
                )
                locked = int(
                    self._session.execute(
                        select(func.count(GrievanceDepartmentTask.id)).where(
                            GrievanceDepartmentTask.transfers_locked.is_(True)
                        )
                    ).scalar_one()
                )
                rows = list(
                    self._session.execute(
                        stmt.order_by(GrievanceDepartmentTask.updated_at.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    ).scalars()
                )
                return rows, total, blocked, locked, True
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return [], 0, 0, 0, False
            raise

    def list_followups(
        self,
        *,
        grievance_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[CitizenFollowup], int, int, bool]:
        try:
            with self._session.begin_nested():
                stmt = select(CitizenFollowup)
                count_stmt = select(func.count(CitizenFollowup.id))
                if grievance_id is not None:
                    stmt = stmt.where(CitizenFollowup.grievance_id == grievance_id)
                    count_stmt = count_stmt.where(CitizenFollowup.grievance_id == grievance_id)
                total = int(self._session.execute(count_stmt).scalar_one())
                human_count = int(
                    self._session.execute(
                        select(func.count(CitizenFollowup.id)).where(
                            CitizenFollowup.status == "HUMAN_REVIEW_REQUIRED"
                        )
                    ).scalar_one()
                )
                rows = list(
                    self._session.execute(
                        stmt.order_by(CitizenFollowup.created_at.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    ).scalars()
                )
                return rows, total, human_count, True
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return [], 0, 0, False
            raise

    def list_evidence(
        self,
        *,
        grievance_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[GrievanceAttachment], int, bool]:
        try:
            with self._session.begin_nested():
                stmt = select(GrievanceAttachment)
                count_stmt = select(func.count(GrievanceAttachment.id))
                if grievance_id is not None:
                    stmt = stmt.where(GrievanceAttachment.grievance_id == grievance_id)
                    count_stmt = count_stmt.where(
                        GrievanceAttachment.grievance_id == grievance_id
                    )
                total = int(self._session.execute(count_stmt).scalar_one())
                rows = list(
                    self._session.execute(
                        stmt.order_by(GrievanceAttachment.created_at.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    ).scalars()
                )
                return rows, total, True
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return [], 0, False
            raise

    def list_audit_logs(
        self,
        *,
        page: int = 1,
        page_size: int = 25,
        action: str | None = None,
        target_entity_type: str | None = None,
    ) -> tuple[list[AdminAuditEvent], int, bool]:
        try:
            with self._session.begin_nested():
                stmt = select(AdminAuditEvent)
                count_stmt = select(func.count(AdminAuditEvent.id))
                if action:
                    clean_action = action.strip().upper()
                    stmt = stmt.where(AdminAuditEvent.action == clean_action)
                    count_stmt = count_stmt.where(AdminAuditEvent.action == clean_action)
                if target_entity_type:
                    clean_type = target_entity_type.strip().upper()
                    stmt = stmt.where(AdminAuditEvent.target_entity_type == clean_type)
                    count_stmt = count_stmt.where(
                        AdminAuditEvent.target_entity_type == clean_type
                    )
                total = int(self._session.execute(count_stmt).scalar_one())
                rows = list(
                    self._session.execute(
                        stmt.order_by(
                            AdminAuditEvent.occurred_at.desc(), AdminAuditEvent.id.desc()
                        )
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    ).scalars()
                )
                return rows, total, True
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return [], 0, False
            raise

    def list_ai_telemetry(self) -> tuple[bool, int, list[AIExecutionEvent], dict[UUID, AIExecutionRun]]:
        try:
            with self._session.begin_nested():
                total_runs = int(
                    self._session.execute(select(func.count(AIExecutionRun.id))).scalar_one()
                )
                events = list(
                    self._session.execute(
                        select(AIExecutionEvent)
                        .order_by(AIExecutionEvent.created_at.desc())
                        .limit(1000)
                    ).scalars()
                )
                run_ids = {ev.run_id for ev in events}
                runs: dict[UUID, AIExecutionRun] = {}
                if run_ids:
                    for run in self._session.execute(
                        select(AIExecutionRun).where(AIExecutionRun.id.in_(list(run_ids)))
                    ).scalars():
                        runs[run.id] = run
                return True, total_runs, events, runs
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return False, 0, [], {}
            raise

    def list_notifications(
        self, *, page: int = 1, page_size: int = 25
    ) -> tuple[list[NotificationOutbox], dict[UUID, dict[str, str]], int]:
        try:
            with self._session.begin_nested():
                total = int(
                    self._session.execute(select(func.count(NotificationOutbox.id))).scalar_one()
                )
                outbox_rows = list(
                    self._session.execute(
                        select(NotificationOutbox)
                        .order_by(NotificationOutbox.created_at.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    ).scalars()
                )
                outbox_ids = [row.id for row in outbox_rows]
                deliveries_map: dict[UUID, dict[str, str]] = defaultdict(dict)
                if outbox_ids:
                    for outbox_id, channel, status in self._session.execute(
                        select(
                            NotificationDelivery.outbox_id,
                            NotificationDelivery.channel,
                            NotificationDelivery.status,
                        ).where(NotificationDelivery.outbox_id.in_(outbox_ids))
                    ).all():
                        deliveries_map[outbox_id][channel] = status
                return outbox_rows, deliveries_map, total
        except (OperationalError, ProgrammingError) as exc:
            if is_table_missing_error(exc):
                return [], {}, 0
            raise

    def write_audit_event(
        self,
        *,
        actor_user_id: UUID,
        action: str,
        target_entity_type: str,
        target_entity_id: str,
        reason: str,
        previous_state: dict[str, Any],
        new_state: dict[str, Any],
        outcome: str = "SUCCEEDED",
        correlation_id: str | None = None,
    ) -> AdminAuditEvent:
        event = AdminAuditEvent(
            id=uuid4(),
            actor_user_id=actor_user_id,
            action=action,
            target_entity_type=target_entity_type,
            target_entity_id=target_entity_id,
            reason=reason.strip(),
            previous_state=previous_state,
            new_state=new_state,
            outcome=outcome,
            correlation_id=correlation_id or f"adm-{uuid4().hex[:16]}",
        )
        self._session.add(event)
        return event

    def add_membership(self, membership: DepartmentMembership) -> DepartmentMembership:
        self._session.add(membership)
        self._session.flush()
        return membership

    def _table_name(self, base: str) -> str:
        return f"app.{base}" if _supports_for_update(self._session) else base

    def _uuid_param(self, value: UUID) -> Any:
        return value if _supports_for_update(self._session) else value.hex

    def insert_admin_assignment(
        self,
        *,
        assignment_id: UUID,
        grievance_id: UUID,
        department_id: str,
        officer_membership_id: UUID,
        admin_user_id: UUID,
        assigned_at: datetime,
        assignment_reason: str,
    ) -> None:
        table = self._table_name("grievance_assignments")
        self._session.execute(
            text(
                f"INSERT INTO {table} ("
                "id, grievance_id, department_id, officer_membership_id, "
                "assigned_by_membership_id, assigned_by_admin_user_id, "
                "officer_role_snapshot, assigned_by_role_snapshot, assigned_at, "
                "assignment_reason, is_active, created_at, updated_at"
                ") VALUES ("
                ":id, :grievance_id, :department_id, :officer_membership_id, "
                "NULL, :admin_user_id, 'OFFICER', 'ADMIN', :assigned_at, "
                ":assignment_reason, :is_active, :created_at, :updated_at"
                ")"
            ),
            {
                "id": self._uuid_param(assignment_id),
                "grievance_id": self._uuid_param(grievance_id),
                "department_id": department_id,
                "officer_membership_id": self._uuid_param(officer_membership_id),
                "admin_user_id": self._uuid_param(admin_user_id),
                "assigned_at": assigned_at,
                "assignment_reason": assignment_reason,
                "is_active": True if _supports_for_update(self._session) else 1,
                "created_at": assigned_at,
                "updated_at": assigned_at,
            },
        )
        self._session.flush()

    def end_assignment_by_admin(
        self,
        *,
        assignment_id: UUID,
        admin_user_id: UUID,
        ended_at: datetime,
        end_reason: str,
    ) -> None:
        table = self._table_name("grievance_assignments")
        self._session.execute(
            text(
                f"UPDATE {table} SET "
                "is_active = :is_active, ended_at = :ended_at, "
                "ended_by_membership_id = NULL, ended_by_admin_user_id = :admin_user_id, "
                "end_reason = :end_reason, updated_at = :updated_at "
                "WHERE id = :id"
            ),
            {
                "id": self._uuid_param(assignment_id),
                "is_active": False if _supports_for_update(self._session) else 0,
                "ended_at": ended_at,
                "admin_user_id": self._uuid_param(admin_user_id),
                "end_reason": end_reason,
                "updated_at": ended_at,
            },
        )
        self._session.flush()

    def insert_admin_workflow_audit(
        self,
        *,
        audit_id: UUID,
        grievance_id: UUID,
        assignment_id: UUID,
        action_type: str,
        previous_status: str,
        new_status: str,
        admin_user_id: UUID,
        department_id: str,
        target_officer_membership_id: UUID,
        internal_reason: str,
        grievance_version: int,
        occurred_at: datetime,
    ) -> None:
        table = self._table_name("grievance_workflow_audit")
        self._session.execute(
            text(
                f"INSERT INTO {table} ("
                "id, grievance_id, assignment_id, action_type, previous_status, new_status, "
                "actor_membership_id, actor_admin_user_id, actor_role_snapshot, "
                "department_id, target_officer_membership_id, internal_reason, "
                "grievance_version, occurred_at"
                ") VALUES ("
                ":id, :grievance_id, :assignment_id, :action_type, :previous_status, :new_status, "
                "NULL, :admin_user_id, 'ADMIN', "
                ":department_id, :target_officer_membership_id, :internal_reason, "
                ":grievance_version, :occurred_at"
                ")"
            ),
            {
                "id": self._uuid_param(audit_id),
                "grievance_id": self._uuid_param(grievance_id),
                "assignment_id": self._uuid_param(assignment_id),
                "action_type": action_type,
                "previous_status": previous_status,
                "new_status": new_status,
                "admin_user_id": self._uuid_param(admin_user_id),
                "department_id": department_id,
                "target_officer_membership_id": self._uuid_param(target_officer_membership_id),
                "internal_reason": internal_reason,
                "grievance_version": grievance_version,
                "occurred_at": occurred_at,
            },
        )
        self._session.flush()

    def get_assignment_admin_user_map(self, grievance_id: UUID) -> dict[UUID, UUID]:
        table = self._table_name("grievance_assignments")
        try:
            with self._session.begin_nested():
                rows = self._session.execute(
                    text(
                        f"SELECT id, assigned_by_admin_user_id FROM {table} "
                        "WHERE grievance_id = :grievance_id AND assigned_by_admin_user_id IS NOT NULL"
                    ),
                    {"grievance_id": self._uuid_param(grievance_id)},
                ).all()
                result: dict[UUID, UUID] = {}
                for aid, uid in rows:
                    aid_uuid = aid if isinstance(aid, UUID) else UUID(str(aid))
                    uid_uuid = uid if isinstance(uid, UUID) else UUID(str(uid))
                    result[aid_uuid] = uid_uuid
                return result
        except (OperationalError, ProgrammingError) as exc:
            if is_column_missing_error(exc) or is_table_missing_error(exc):
                return {}
            raise

    def get_assignment_admin_user_map_by_ids(
        self, assignment_ids: list[UUID]
    ) -> dict[UUID, UUID]:
        """Bulk lookup of assigned_by_admin_user_id for a list of assignment IDs (zero N+1)."""
        if not assignment_ids:
            return {}
        table = self._table_name("grievance_assignments")
        placeholders = ", ".join(f":id_{idx}" for idx in range(len(assignment_ids)))
        params = {
            f"id_{idx}": self._uuid_param(aid) for idx, aid in enumerate(assignment_ids)
        }
        try:
            with self._session.begin_nested():
                rows = self._session.execute(
                    text(
                        f"SELECT id, assigned_by_admin_user_id FROM {table} "
                        f"WHERE id IN ({placeholders}) AND assigned_by_admin_user_id IS NOT NULL"
                    ),
                    params,
                ).all()
                result: dict[UUID, UUID] = {}
                for aid, uid in rows:
                    aid_uuid = aid if isinstance(aid, UUID) else UUID(str(aid))
                    uid_uuid = uid if isinstance(uid, UUID) else UUID(str(uid))
                    result[aid_uuid] = uid_uuid
                return result
        except (OperationalError, ProgrammingError) as exc:
            if is_column_missing_error(exc) or is_table_missing_error(exc):
                return {}
            raise

    def add_assignment(self, assignment: GrievanceAssignment) -> GrievanceAssignment:
        self._session.add(assignment)
        self._session.flush()
        return assignment

    def add_workflow_audit(self, audit: GrievanceWorkflowAudit) -> None:
        self._session.add(audit)

    def add_grievance_event(self, event: GrievanceEvent) -> None:
        self._session.add(event)

    def add_notification_outbox(self, outbox: NotificationOutbox) -> None:
        try:
            self._session.add(outbox)
        except SQLAlchemyError:
            pass

    def flush(self) -> None:
        self._session.flush()

    def commit(self) -> None:
        self._session.commit()

    def rollback(self) -> None:
        self._session.rollback()

    def membership_id_map(self, ids: set[UUID]) -> dict[UUID, tuple[DepartmentMembership, Profile | None]]:
        if not ids:
            return {}
        rows = self._session.execute(
            select(DepartmentMembership, Profile)
            .outerjoin(Profile, Profile.id == DepartmentMembership.user_id)
            .where(DepartmentMembership.id.in_(list(ids)))
        ).all()
        return {mem.id: (mem, prof) for mem, prof in rows}

    def get_tracking_number_map(self, grievance_ids: set[UUID]) -> dict[UUID, tuple[str, str]]:
        if not grievance_ids:
            return {}
        rows = self._session.execute(
            select(Grievance.id, Grievance.tracking_number, Grievance.department_id).where(
                Grievance.id.in_(list(grievance_ids))
            )
        ).all()
        return {gid: (tracking, dept_id) for gid, tracking, dept_id in rows}
