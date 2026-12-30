from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func, literal_column, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from ..models.department import Department
from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_workflow import (
    GrievanceAssignment,
    GrievanceResolution,
    GrievanceWorkflowAudit,
    GrievanceWorkflowRequest,
)
from ..models.profile import Profile
from ._support import one_or_none
from .grievance import (
    GrievanceProjectionRow,
    StaffGrievanceFilters,
    _row_to_projection,
)
from .grievance import GrievanceRepository
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryIntegrityError,
    RepositoryValidationError,
    execute_projected_page,
    translate_sqlalchemy_error,
)

_WORKFLOW_TABLE_NAMES = (
    "grievance_assignments",
    "grievance_resolutions",
    "grievance_workflow_audit",
    "grievance_workflow_requests",
)


@dataclass(frozen=True, slots=True)
class StaffMembershipSnapshot:
    """Authoritative database membership + profile state for a staff actor or target."""

    membership_id: UUID
    user_id: UUID
    department_id: str
    department_role: str
    membership_active: bool
    platform_role: str
    profile_active: bool
    display_name: str | None


@dataclass(frozen=True, slots=True)
class EligibleOfficerRow:
    membership_id: UUID
    display_name: str | None
    department_id: str
    department_role: str
    is_active: bool
    active_assigned_count: int
    active_in_progress_count: int
    active_overdue_count: int
    total_active_count: int


@dataclass(frozen=True, slots=True)
class DepartmentWorkloadRow:
    department_id: str
    department_name: str
    submitted_count: int
    assigned_count: int
    in_progress_count: int
    resolved_count: int
    overdue_open_count: int
    due_within_24_hours_count: int
    sensitive_open_count: int
    active_officer_count: int
    open_total: int
    reopened_count: int = 0
    closed_count: int = 0


@dataclass(frozen=True, slots=True)
class AssignmentProjectionRow:
    id: UUID
    grievance_id: UUID
    department_id: str
    officer_membership_id: UUID
    officer_display_name: str | None
    assigned_by_membership_id: UUID | None
    assigned_by_display_name: str | None
    officer_role_snapshot: str
    assigned_by_role_snapshot: str
    assigned_at: datetime
    assignment_reason: str | None
    is_active: bool
    ended_at: datetime | None
    ended_by_membership_id: UUID | None
    ended_by_display_name: str | None
    end_reason: str | None


@dataclass(frozen=True, slots=True)
class ResolutionProjectionRow:
    id: UUID
    grievance_id: UUID
    assignment_id: UUID
    resolved_by_membership_id: UUID
    resolved_by_display_name: str | None
    department_id: str
    resolution_cycle: int
    public_resolution_summary: str
    internal_resolution_notes: str | None
    resolved_at: datetime


@dataclass(frozen=True, slots=True)
class WorkflowAuditProjectionRow:
    id: UUID
    grievance_id: UUID
    assignment_id: UUID | None
    action_type: str
    previous_status: str
    new_status: str
    actor_membership_id: UUID | None
    actor_display_name: str | None
    actor_role_snapshot: str
    department_id: str
    target_officer_membership_id: UUID | None
    target_officer_display_name: str | None
    internal_reason: str | None
    grievance_version: int
    occurred_at: datetime


class GrievanceWorkflowRepository:
    """Data-access layer for Phase 5B grievance assignment, work execution, and resolution."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        return self._session

    def workflow_tables_present(self) -> bool:
        """Return True iff all four Migration 007 workflow tables exist in the bound DB."""
        bind = self._session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
        try:
            with self._session.no_autoflush:
                if dialect_name == "postgresql":
                    row = self._session.execute(
                        text(
                            "SELECT "
                            "pg_catalog.to_regclass('app.grievance_assignments') IS NOT NULL "
                            "AND pg_catalog.to_regclass('app.grievance_resolutions') IS NOT NULL "
                            "AND pg_catalog.to_regclass('app.grievance_workflow_audit') IS NOT NULL "
                            "AND pg_catalog.to_regclass('app.grievance_workflow_requests') IS NOT NULL"
                        )
                    ).scalar_one()
                    return bool(row)
                count = self._session.execute(
                    text(
                        "SELECT COUNT(*) FROM sqlite_master "
                        "WHERE type = 'table' "
                        "AND name IN ("
                        "'grievance_assignments', "
                        "'grievance_resolutions', "
                        "'grievance_workflow_audit', "
                        "'grievance_workflow_requests'"
                        ")"
                    )
                ).scalar_one()
                return int(count or 0) == len(_WORKFLOW_TABLE_NAMES)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def admin_attribution_columns_present(self) -> bool:
        """Return True iff Migration 019 admin attribution columns exist in the bound DB."""
        bind = self._session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else ""
        try:
            with self._session.no_autoflush:
                if dialect_name == "postgresql":
                    count = self._session.execute(
                        text(
                            "SELECT COUNT(*) FROM information_schema.columns "
                            "WHERE table_schema = 'app' AND ("
                            "(table_name = 'grievance_assignments' AND column_name IN ('assigned_by_admin_user_id', 'ended_by_admin_user_id')) "
                            "OR (table_name = 'grievance_workflow_audit' AND column_name = 'actor_admin_user_id')"
                            ")"
                        )
                    ).scalar_one()
                    return int(count or 0) == 3
                a_cols = {
                    row[1]
                    for row in self._session.execute(
                        text("PRAGMA table_info('grievance_assignments')")
                    ).all()
                }
                w_cols = {
                    row[1]
                    for row in self._session.execute(
                        text("PRAGMA table_info('grievance_workflow_audit')")
                    ).all()
                }
                return (
                    "assigned_by_admin_user_id" in a_cols
                    and "ended_by_admin_user_id" in a_cols
                    and "actor_admin_user_id" in w_cols
                )
        except SQLAlchemyError:
            return False

    def get_membership_with_profile(
        self,
        membership_id: UUID,
    ) -> StaffMembershipSnapshot | None:
        if not isinstance(membership_id, UUID):
            raise RepositoryValidationError("membership_id must be a UUID.")
        stmt = (
            select(
                DepartmentMembership.id,
                DepartmentMembership.user_id,
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
                DepartmentMembership.is_active,
                Profile.platform_role,
                Profile.is_active,
                Profile.display_name,
            )
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .where(DepartmentMembership.id == membership_id)
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                if row is None:
                    return None
                return StaffMembershipSnapshot(
                    membership_id=row[0],
                    user_id=row[1],
                    department_id=row[2],
                    department_role=row[3],
                    membership_active=bool(row[4]),
                    platform_role=row[5],
                    profile_active=bool(row[6]),
                    display_name=row[7],
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_active_membership_for_user_in_department(
        self,
        user_id: UUID,
        department_id: str,
    ) -> StaffMembershipSnapshot | None:
        if not isinstance(user_id, UUID):
            raise RepositoryValidationError("user_id must be a UUID.")
        stmt = (
            select(
                DepartmentMembership.id,
                DepartmentMembership.user_id,
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
                DepartmentMembership.is_active,
                Profile.platform_role,
                Profile.is_active,
                Profile.display_name,
            )
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .where(
                DepartmentMembership.user_id == user_id,
                DepartmentMembership.department_id == department_id,
                DepartmentMembership.is_active.is_(True),
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                if row is None:
                    return None
                return StaffMembershipSnapshot(
                    membership_id=row[0],
                    user_id=row[1],
                    department_id=row[2],
                    department_role=row[3],
                    membership_active=bool(row[4]),
                    platform_role=row[5],
                    profile_active=bool(row[6]),
                    display_name=row[7],
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_eligible_officers_with_workload(
        self,
        department_id: str,
        *,
        now: datetime,
    ) -> list[EligibleOfficerRow]:
        active_assigned = func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            Grievance.id.is_not(None),
                            Grievance.status == "ASSIGNED",
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )
        active_in_progress = func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            Grievance.id.is_not(None),
                            Grievance.status == "IN_PROGRESS",
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )
        active_overdue = func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            Grievance.id.is_not(None),
                            Grievance.status.in_(("ASSIGNED", "IN_PROGRESS")),
                            Grievance.sla_due_at < now,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )
        total_active = func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            Grievance.id.is_not(None),
                            Grievance.status.in_(("ASSIGNED", "IN_PROGRESS")),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        )

        stmt = (
            select(
                DepartmentMembership.id,
                Profile.display_name,
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
                DepartmentMembership.is_active,
                active_assigned,
                active_in_progress,
                active_overdue,
                total_active.label("total_active"),
            )
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .outerjoin(
                GrievanceAssignment,
                and_(
                    GrievanceAssignment.officer_membership_id == DepartmentMembership.id,
                    GrievanceAssignment.is_active.is_(True),
                    GrievanceAssignment.department_id == DepartmentMembership.department_id,
                ),
            )
            .outerjoin(Grievance, Grievance.id == GrievanceAssignment.grievance_id)
            .where(
                DepartmentMembership.department_id == department_id,
                DepartmentMembership.department_role == "OFFICER",
                DepartmentMembership.is_active.is_(True),
                Profile.platform_role == "STAFF",
                Profile.is_active.is_(True),
            )
            .group_by(
                DepartmentMembership.id,
                Profile.display_name,
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
                DepartmentMembership.is_active,
            )
            .order_by(
                total_active.asc(),
                Profile.display_name.asc(),
                DepartmentMembership.id.asc(),
            )
        )
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(stmt).all()
                return [
                    EligibleOfficerRow(
                        membership_id=r[0],
                        display_name=r[1],
                        department_id=r[2],
                        department_role=r[3],
                        is_active=bool(r[4]),
                        active_assigned_count=int(r[5] or 0),
                        active_in_progress_count=int(r[6] or 0),
                        active_overdue_count=int(r[7] or 0),
                        total_active_count=int(r[8] or 0),
                    )
                    for r in rows
                ]
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_department_workload(
        self,
        department_id: str,
        *,
        now: datetime,
        due_soon_cutoff: datetime,
    ) -> DepartmentWorkloadRow | None:
        dept_row = None
        try:
            with self._session.no_autoflush:
                dept_row = self._session.execute(
                    select(Department.department_id, Department.department_name)
                    .where(Department.department_id == department_id)
                    .limit(1)
                ).first()
                if dept_row is None:
                    return None

                agg_row = self._session.execute(
                    select(
                        func.coalesce(
                            func.sum(case((Grievance.status == "SUBMITTED", 1), else_=0)),
                            0,
                        ),
                        func.coalesce(
                            func.sum(case((Grievance.status == "ASSIGNED", 1), else_=0)),
                            0,
                        ),
                        func.coalesce(
                            func.sum(case((Grievance.status == "IN_PROGRESS", 1), else_=0)),
                            0,
                        ),
                        func.coalesce(
                            func.sum(case((Grievance.status == "RESOLVED", 1), else_=0)),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                case(
                                    (
                                        and_(
                                            Grievance.status.notin_(("RESOLVED", "CLOSED")),
                                            Grievance.sla_due_at < now,
                                        ),
                                        1,
                                    ),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                case(
                                    (
                                        and_(
                                            Grievance.status.notin_(("RESOLVED", "CLOSED")),
                                            Grievance.sla_due_at >= now,
                                            Grievance.sla_due_at <= due_soon_cutoff,
                                        ),
                                        1,
                                    ),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                case(
                                    (
                                        and_(
                                            Grievance.status.notin_(("RESOLVED", "CLOSED")),
                                            or_(
                                                Grievance.is_sensitive.is_(True),
                                                Grievance.identity_hiding.is_(True),
                                            ),
                                        ),
                                        1,
                                    ),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(
                                case(
                                    (
                                        Grievance.status.notin_(("RESOLVED", "CLOSED")),
                                        1,
                                    ),
                                    else_=0,
                                )
                            ),
                            0,
                        ),
                        func.coalesce(
                            func.sum(case((Grievance.status == "REOPENED", 1), else_=0)),
                            0,
                        ),
                        func.coalesce(
                            func.sum(case((Grievance.status == "CLOSED", 1), else_=0)),
                            0,
                        ),
                    ).where(Grievance.department_id == department_id)
                ).one()

                active_officer_count = self._session.execute(
                    select(func.count())
                    .select_from(DepartmentMembership)
                    .join(Profile, Profile.id == DepartmentMembership.user_id)
                    .where(
                        DepartmentMembership.department_id == department_id,
                        DepartmentMembership.department_role == "OFFICER",
                        DepartmentMembership.is_active.is_(True),
                        Profile.platform_role == "STAFF",
                        Profile.is_active.is_(True),
                    )
                ).scalar_one()

                return DepartmentWorkloadRow(
                    department_id=dept_row[0],
                    department_name=dept_row[1],
                    submitted_count=int(agg_row[0] or 0),
                    assigned_count=int(agg_row[1] or 0),
                    in_progress_count=int(agg_row[2] or 0),
                    resolved_count=int(agg_row[3] or 0),
                    overdue_open_count=int(agg_row[4] or 0),
                    due_within_24_hours_count=int(agg_row[5] or 0),
                    sensitive_open_count=int(agg_row[6] or 0),
                    open_total=int(agg_row[7] or 0),
                    reopened_count=int(agg_row[8] or 0),
                    closed_count=int(agg_row[9] or 0),
                    active_officer_count=int(active_officer_count or 0),
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_assigned_to_officer(
        self,
        officer_membership_ids: Sequence[UUID],
        *,
        filters: StaffGrievanceFilters | None = None,
        now: datetime,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceProjectionRow]:
        if not officer_membership_ids:
            raise RepositoryValidationError(
                "At least one active officer membership is required."
            )

        conditions = [
            GrievanceAssignment.is_active.is_(True),
            GrievanceAssignment.officer_membership_id.in_(list(officer_membership_ids)),
            GrievanceAssignment.department_id == Grievance.department_id,
        ]
        if filters is not None:
            if filters.department_id is not None:
                conditions.append(Grievance.department_id == filters.department_id)
            if filters.status is not None:
                conditions.append(Grievance.status == filters.status)
            if filters.category_id is not None:
                conditions.append(Grievance.category_id == filters.category_id)
            if filters.priority is not None:
                conditions.append(Grievance.priority == filters.priority)
            if filters.overdue is True:
                conditions.append(
                    and_(
                        Grievance.status.notin_(("RESOLVED", "CLOSED")),
                        Grievance.sla_due_at < now,
                    )
                )
            elif filters.overdue is False:
                conditions.append(
                    or_(
                        Grievance.status.in_(("RESOLVED", "CLOSED")),
                        Grievance.sla_due_at >= now,
                    )
                )

        where_clause = and_(*conditions)
        stmt = (
            GrievanceRepository(self._session)
            ._base_joined_select()
            .join(
                GrievanceAssignment,
                GrievanceAssignment.grievance_id == Grievance.id,
            )
            .where(where_clause)
            .order_by(Grievance.sla_due_at.asc(), Grievance.id.asc())
        )
        count_stmt = (
            select(func.count())
            .select_from(Grievance)
            .join(
                GrievanceAssignment,
                GrievanceAssignment.grievance_id == Grievance.id,
            )
            .where(where_clause)
        )
        return execute_projected_page(
            self._session,
            stmt,
            count_stmt,
            pagination or PaginationRequest(),
            _row_to_projection,
        )

    def get_active_assignments_for_grievances(
        self,
        grievance_ids: Sequence[UUID],
    ) -> dict[UUID, AssignmentProjectionRow]:
        if not grievance_ids:
            return {}
        if not self.workflow_tables_present():
            return {}
        officer_mem = aliased(DepartmentMembership)
        sup_mem = aliased(DepartmentMembership)
        officer_prof = aliased(Profile)
        sup_prof = aliased(Profile)
        has_admin_cols = self.admin_attribution_columns_present()
        if has_admin_cols:
            admin_prof = aliased(Profile)
            assigned_by_name_expr = func.coalesce(
                sup_prof.display_name, admin_prof.display_name
            )
        else:
            admin_prof = None
            assigned_by_name_expr = sup_prof.display_name
        stmt = (
            select(
                GrievanceAssignment.id,
                GrievanceAssignment.grievance_id,
                GrievanceAssignment.department_id,
                GrievanceAssignment.officer_membership_id,
                officer_prof.display_name,
                GrievanceAssignment.assigned_by_membership_id,
                assigned_by_name_expr,
                GrievanceAssignment.officer_role_snapshot,
                GrievanceAssignment.assigned_by_role_snapshot,
                GrievanceAssignment.assigned_at,
                GrievanceAssignment.assignment_reason,
                GrievanceAssignment.is_active,
                GrievanceAssignment.ended_at,
                GrievanceAssignment.ended_by_membership_id,
                GrievanceAssignment.end_reason,
            )
            .join(officer_mem, officer_mem.id == GrievanceAssignment.officer_membership_id)
            .join(officer_prof, officer_prof.id == officer_mem.user_id)
            .outerjoin(sup_mem, sup_mem.id == GrievanceAssignment.assigned_by_membership_id)
            .outerjoin(sup_prof, sup_prof.id == sup_mem.user_id)
        )
        if admin_prof is not None:
            stmt = stmt.outerjoin(
                admin_prof,
                admin_prof.id == literal_column("grievance_assignments.assigned_by_admin_user_id"),
            )
        stmt = stmt.where(
            GrievanceAssignment.grievance_id.in_(list(grievance_ids)),
            GrievanceAssignment.is_active.is_(True),
        )
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(stmt).all()
                return {
                    r[1]: AssignmentProjectionRow(
                        id=r[0],
                        grievance_id=r[1],
                        department_id=r[2],
                        officer_membership_id=r[3],
                        officer_display_name=r[4],
                        assigned_by_membership_id=r[5],
                        assigned_by_display_name=r[6],
                        officer_role_snapshot=r[7],
                        assigned_by_role_snapshot=r[8],
                        assigned_at=r[9],
                        assignment_reason=r[10],
                        is_active=bool(r[11]),
                        ended_at=r[12],
                        ended_by_membership_id=r[13],
                        ended_by_display_name=None,
                        end_reason=r[14],
                    )
                    for r in rows
                }
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_latest_resolution_for_grievance(
        self,
        grievance_id: UUID,
    ) -> ResolutionProjectionRow | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        if not self.workflow_tables_present():
            return None
        res_mem = aliased(DepartmentMembership)
        res_prof = aliased(Profile)
        stmt = (
            select(
                GrievanceResolution.id,
                GrievanceResolution.grievance_id,
                GrievanceResolution.assignment_id,
                GrievanceResolution.resolved_by_membership_id,
                res_prof.display_name,
                GrievanceResolution.department_id,
                GrievanceResolution.resolution_cycle,
                GrievanceResolution.public_resolution_summary,
                GrievanceResolution.internal_resolution_notes,
                GrievanceResolution.resolved_at,
            )
            .join(res_mem, res_mem.id == GrievanceResolution.resolved_by_membership_id)
            .join(res_prof, res_prof.id == res_mem.user_id)
            .where(GrievanceResolution.grievance_id == grievance_id)
            .order_by(
                GrievanceResolution.resolution_cycle.desc(),
                GrievanceResolution.resolved_at.desc(),
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                if row is None:
                    return None
                return ResolutionProjectionRow(
                    id=row[0],
                    grievance_id=row[1],
                    assignment_id=row[2],
                    resolved_by_membership_id=row[3],
                    resolved_by_display_name=row[4],
                    department_id=row[5],
                    resolution_cycle=int(row[6]),
                    public_resolution_summary=row[7],
                    internal_resolution_notes=row[8],
                    resolved_at=row[9],
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_assignment_history(
        self,
        grievance_id: UUID,
    ) -> list[AssignmentProjectionRow]:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        officer_mem = aliased(DepartmentMembership)
        sup_mem = aliased(DepartmentMembership)
        end_mem = aliased(DepartmentMembership)
        officer_prof = aliased(Profile)
        sup_prof = aliased(Profile)
        end_prof = aliased(Profile)
        has_admin_cols = self.admin_attribution_columns_present()
        if has_admin_cols:
            assigned_admin_prof = aliased(Profile)
            ended_admin_prof = aliased(Profile)
            assigned_by_name_expr = func.coalesce(
                sup_prof.display_name, assigned_admin_prof.display_name
            )
            ended_by_name_expr = func.coalesce(
                end_prof.display_name, ended_admin_prof.display_name
            )
        else:
            assigned_admin_prof = None
            ended_admin_prof = None
            assigned_by_name_expr = sup_prof.display_name
            ended_by_name_expr = end_prof.display_name
        stmt = (
            select(
                GrievanceAssignment.id,
                GrievanceAssignment.grievance_id,
                GrievanceAssignment.department_id,
                GrievanceAssignment.officer_membership_id,
                officer_prof.display_name,
                GrievanceAssignment.assigned_by_membership_id,
                assigned_by_name_expr,
                GrievanceAssignment.officer_role_snapshot,
                GrievanceAssignment.assigned_by_role_snapshot,
                GrievanceAssignment.assigned_at,
                GrievanceAssignment.assignment_reason,
                GrievanceAssignment.is_active,
                GrievanceAssignment.ended_at,
                GrievanceAssignment.ended_by_membership_id,
                ended_by_name_expr,
                GrievanceAssignment.end_reason,
            )
            .join(officer_mem, officer_mem.id == GrievanceAssignment.officer_membership_id)
            .join(officer_prof, officer_prof.id == officer_mem.user_id)
            .outerjoin(sup_mem, sup_mem.id == GrievanceAssignment.assigned_by_membership_id)
            .outerjoin(sup_prof, sup_prof.id == sup_mem.user_id)
            .outerjoin(end_mem, end_mem.id == GrievanceAssignment.ended_by_membership_id)
            .outerjoin(end_prof, end_prof.id == end_mem.user_id)
        )
        if assigned_admin_prof is not None and ended_admin_prof is not None:
            stmt = stmt.outerjoin(
                assigned_admin_prof,
                assigned_admin_prof.id == literal_column("grievance_assignments.assigned_by_admin_user_id"),
            ).outerjoin(
                ended_admin_prof,
                ended_admin_prof.id == literal_column("grievance_assignments.ended_by_admin_user_id"),
            )
        stmt = (
            stmt.where(GrievanceAssignment.grievance_id == grievance_id)
            .order_by(
                GrievanceAssignment.assigned_at.asc(),
                GrievanceAssignment.id.asc(),
            )
        )
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(stmt).all()
                return [
                    AssignmentProjectionRow(
                        id=r[0],
                        grievance_id=r[1],
                        department_id=r[2],
                        officer_membership_id=r[3],
                        officer_display_name=r[4],
                        assigned_by_membership_id=r[5],
                        assigned_by_display_name=r[6],
                        officer_role_snapshot=r[7],
                        assigned_by_role_snapshot=r[8],
                        assigned_at=r[9],
                        assignment_reason=r[10],
                        is_active=bool(r[11]),
                        ended_at=r[12],
                        ended_by_membership_id=r[13],
                        ended_by_display_name=r[14],
                        end_reason=r[15],
                    )
                    for r in rows
                ]
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_workflow_audit(
        self,
        grievance_id: UUID,
    ) -> list[WorkflowAuditProjectionRow]:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        actor_mem = aliased(DepartmentMembership)
        target_mem = aliased(DepartmentMembership)
        actor_prof = aliased(Profile)
        target_prof = aliased(Profile)
        has_admin_cols = self.admin_attribution_columns_present()
        if has_admin_cols:
            actor_admin_prof = aliased(Profile)
            actor_name_expr = func.coalesce(
                actor_prof.display_name, actor_admin_prof.display_name
            )
        else:
            actor_admin_prof = None
            actor_name_expr = actor_prof.display_name
        stmt = (
            select(
                GrievanceWorkflowAudit.id,
                GrievanceWorkflowAudit.grievance_id,
                GrievanceWorkflowAudit.assignment_id,
                GrievanceWorkflowAudit.action_type,
                GrievanceWorkflowAudit.previous_status,
                GrievanceWorkflowAudit.new_status,
                GrievanceWorkflowAudit.actor_membership_id,
                actor_name_expr,
                GrievanceWorkflowAudit.actor_role_snapshot,
                GrievanceWorkflowAudit.department_id,
                GrievanceWorkflowAudit.target_officer_membership_id,
                target_prof.display_name,
                GrievanceWorkflowAudit.internal_reason,
                GrievanceWorkflowAudit.grievance_version,
                GrievanceWorkflowAudit.occurred_at,
            )
            .outerjoin(actor_mem, actor_mem.id == GrievanceWorkflowAudit.actor_membership_id)
            .outerjoin(actor_prof, actor_prof.id == actor_mem.user_id)
            .outerjoin(
                target_mem,
                target_mem.id == GrievanceWorkflowAudit.target_officer_membership_id,
            )
            .outerjoin(target_prof, target_prof.id == target_mem.user_id)
        )
        if actor_admin_prof is not None:
            stmt = stmt.outerjoin(
                actor_admin_prof,
                actor_admin_prof.id == literal_column("grievance_workflow_audit.actor_admin_user_id"),
            )
        stmt = (
            stmt.where(GrievanceWorkflowAudit.grievance_id == grievance_id)
            .order_by(
                GrievanceWorkflowAudit.occurred_at.asc(),
                GrievanceWorkflowAudit.id.asc(),
            )
        )
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(stmt).all()
                return [
                    WorkflowAuditProjectionRow(
                        id=r[0],
                        grievance_id=r[1],
                        assignment_id=r[2],
                        action_type=r[3],
                        previous_status=r[4],
                        new_status=r[5],
                        actor_membership_id=r[6],
                        actor_display_name=r[7],
                        actor_role_snapshot=r[8],
                        department_id=r[9],
                        target_officer_membership_id=r[10],
                        target_officer_display_name=r[11],
                        internal_reason=r[12],
                        grievance_version=int(r[13]),
                        occurred_at=r[14],
                    )
                    for r in rows
                ]
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def lock_grievance_for_update(self, grievance_id: UUID) -> Grievance | None:
        """Step 1 of deterministic workflow lock hierarchy: lock target grievance row."""
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        stmt = (
            select(Grievance)
            .where(Grievance.id == grievance_id)
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def lock_authorization_records_for_update(
        self,
        *,
        actor_user_id: UUID,
        department_id: str,
        target_membership_id: UUID | None = None,
    ) -> tuple[StaffMembershipSnapshot | None, StaffMembershipSnapshot | None]:
        """Step 2-3 of lock hierarchy: lock profiles (id ASC) then memberships (id ASC) FOR UPDATE.

        Never downgrades to FOR KEY SHARE so concurrent active-status/role changes serialize cleanly.
        """
        if not isinstance(actor_user_id, UUID):
            raise RepositoryValidationError("actor_user_id must be a UUID.")

        target_user_id: UUID | None = None
        if target_membership_id is not None:
            if not isinstance(target_membership_id, UUID):
                raise RepositoryValidationError("target_membership_id must be a UUID.")
            with self._session.no_autoflush:
                target_user_id = self._session.execute(
                    select(DepartmentMembership.user_id)
                    .where(DepartmentMembership.id == target_membership_id)
                    .limit(1)
                ).scalar_one_or_none()

        profile_ids = sorted(
            {uid for uid in (actor_user_id, target_user_id) if uid is not None},
            key=lambda u: str(u),
        )
        try:
            with self._session.no_autoflush:
                locked_profiles = {
                    row[0]: (row[1], bool(row[2]), row[3])
                    for row in self._session.execute(
                        select(
                            Profile.id,
                            Profile.platform_role,
                            Profile.is_active,
                            Profile.display_name,
                        )
                        .where(Profile.id.in_(profile_ids))
                        .order_by(Profile.id.asc())
                        .with_for_update()
                    ).all()
                }

                mem_condition = and_(
                    DepartmentMembership.user_id == actor_user_id,
                    DepartmentMembership.department_id == department_id,
                )
                if target_membership_id is not None:
                    mem_condition = or_(
                        mem_condition,
                        DepartmentMembership.id == target_membership_id,
                    )

                locked_memberships = self._session.execute(
                    select(
                        DepartmentMembership.id,
                        DepartmentMembership.user_id,
                        DepartmentMembership.department_id,
                        DepartmentMembership.department_role,
                        DepartmentMembership.is_active,
                    )
                    .where(mem_condition)
                    .order_by(DepartmentMembership.id.asc())
                    .with_for_update()
                ).all()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

        actor_snapshot: StaffMembershipSnapshot | None = None
        target_snapshot: StaffMembershipSnapshot | None = None
        for mem_id, uid, dept_id, dept_role, mem_active in locked_memberships:
            prof = locked_profiles.get(uid)
            if prof is None:
                continue
            plat_role, prof_active, disp_name = prof
            snap = StaffMembershipSnapshot(
                membership_id=mem_id,
                user_id=uid,
                department_id=dept_id,
                department_role=dept_role,
                membership_active=bool(mem_active),
                platform_role=plat_role,
                profile_active=prof_active,
                display_name=disp_name,
            )
            if uid == actor_user_id and dept_id == department_id and mem_active:
                actor_snapshot = snap
            if target_membership_id is not None and mem_id == target_membership_id:
                target_snapshot = snap

        return actor_snapshot, target_snapshot

    def get_assignment_by_id(
        self,
        assignment_id: UUID,
    ) -> AssignmentProjectionRow | None:
        if not isinstance(assignment_id, UUID):
            raise RepositoryValidationError("assignment_id must be a UUID.")
        officer_mem = aliased(DepartmentMembership)
        sup_mem = aliased(DepartmentMembership)
        end_mem = aliased(DepartmentMembership)
        officer_prof = aliased(Profile)
        sup_prof = aliased(Profile)
        end_prof = aliased(Profile)
        has_admin_cols = self.admin_attribution_columns_present()
        if has_admin_cols:
            assigned_admin_prof = aliased(Profile)
            ended_admin_prof = aliased(Profile)
            assigned_by_name_expr = func.coalesce(
                sup_prof.display_name, assigned_admin_prof.display_name
            )
            ended_by_name_expr = func.coalesce(
                end_prof.display_name, ended_admin_prof.display_name
            )
        else:
            assigned_admin_prof = None
            ended_admin_prof = None
            assigned_by_name_expr = sup_prof.display_name
            ended_by_name_expr = end_prof.display_name
        stmt = (
            select(
                GrievanceAssignment.id,
                GrievanceAssignment.grievance_id,
                GrievanceAssignment.department_id,
                GrievanceAssignment.officer_membership_id,
                officer_prof.display_name,
                GrievanceAssignment.assigned_by_membership_id,
                assigned_by_name_expr,
                GrievanceAssignment.officer_role_snapshot,
                GrievanceAssignment.assigned_by_role_snapshot,
                GrievanceAssignment.assigned_at,
                GrievanceAssignment.assignment_reason,
                GrievanceAssignment.is_active,
                GrievanceAssignment.ended_at,
                GrievanceAssignment.ended_by_membership_id,
                ended_by_name_expr,
                GrievanceAssignment.end_reason,
            )
            .join(officer_mem, officer_mem.id == GrievanceAssignment.officer_membership_id)
            .join(officer_prof, officer_prof.id == officer_mem.user_id)
            .outerjoin(sup_mem, sup_mem.id == GrievanceAssignment.assigned_by_membership_id)
            .outerjoin(sup_prof, sup_prof.id == sup_mem.user_id)
            .outerjoin(end_mem, end_mem.id == GrievanceAssignment.ended_by_membership_id)
            .outerjoin(end_prof, end_prof.id == end_mem.user_id)
        )
        if assigned_admin_prof is not None and ended_admin_prof is not None:
            stmt = stmt.outerjoin(
                assigned_admin_prof,
                assigned_admin_prof.id == literal_column("grievance_assignments.assigned_by_admin_user_id"),
            ).outerjoin(
                ended_admin_prof,
                ended_admin_prof.id == literal_column("grievance_assignments.ended_by_admin_user_id"),
            )
        stmt = (
            stmt.where(GrievanceAssignment.id == assignment_id)
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                r = self._session.execute(stmt).first()
                if r is None:
                    return None
                return AssignmentProjectionRow(
                    id=r[0],
                    grievance_id=r[1],
                    department_id=r[2],
                    officer_membership_id=r[3],
                    officer_display_name=r[4],
                    assigned_by_membership_id=r[5],
                    assigned_by_display_name=r[6],
                    officer_role_snapshot=r[7],
                    assigned_by_role_snapshot=r[8],
                    assigned_at=r[9],
                    assignment_reason=r[10],
                    is_active=bool(r[11]),
                    ended_at=r[12],
                    ended_by_membership_id=r[13],
                    ended_by_display_name=r[14],
                    end_reason=r[15],
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_resolution_by_id(
        self,
        resolution_id: UUID,
    ) -> ResolutionProjectionRow | None:
        if not isinstance(resolution_id, UUID):
            raise RepositoryValidationError("resolution_id must be a UUID.")
        res_mem = aliased(DepartmentMembership)
        res_prof = aliased(Profile)
        stmt = (
            select(
                GrievanceResolution.id,
                GrievanceResolution.grievance_id,
                GrievanceResolution.assignment_id,
                GrievanceResolution.resolved_by_membership_id,
                res_prof.display_name,
                GrievanceResolution.department_id,
                GrievanceResolution.resolution_cycle,
                GrievanceResolution.public_resolution_summary,
                GrievanceResolution.internal_resolution_notes,
                GrievanceResolution.resolved_at,
            )
            .join(res_mem, res_mem.id == GrievanceResolution.resolved_by_membership_id)
            .join(res_prof, res_prof.id == res_mem.user_id)
            .where(GrievanceResolution.id == resolution_id)
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                if row is None:
                    return None
                return ResolutionProjectionRow(
                    id=row[0],
                    grievance_id=row[1],
                    assignment_id=row[2],
                    resolved_by_membership_id=row[3],
                    resolved_by_display_name=row[4],
                    department_id=row[5],
                    resolution_cycle=int(row[6]),
                    public_resolution_summary=row[7],
                    internal_resolution_notes=row[8],
                    resolved_at=row[9],
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_active_assignment_for_update(
        self,
        grievance_id: UUID,
    ) -> GrievanceAssignment | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        stmt = (
            select(GrievanceAssignment)
            .where(
                GrievanceAssignment.grievance_id == grievance_id,
                GrievanceAssignment.is_active.is_(True),
            )
            .with_for_update()
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def get_workflow_request_by_idempotency_key(
        self,
        *,
        actor_user_id: UUID,
        grievance_id: UUID,
        action_type: str,
        idempotency_key: UUID,
    ) -> GrievanceWorkflowRequest | None:
        stmt = (
            select(GrievanceWorkflowRequest)
            .where(
                GrievanceWorkflowRequest.actor_user_id == actor_user_id,
                GrievanceWorkflowRequest.grievance_id == grievance_id,
                GrievanceWorkflowRequest.action_type == action_type,
                GrievanceWorkflowRequest.idempotency_key == idempotency_key,
            )
            .limit(1)
        )
        return one_or_none(self._session, stmt)

    def get_workflow_audit_for_request(
        self,
        *,
        grievance_id: UUID,
        action_type: str,
        grievance_version: int,
        assignment_id: UUID | None = None,
    ) -> GrievanceWorkflowAudit | None:
        stmt = select(GrievanceWorkflowAudit).where(
            GrievanceWorkflowAudit.grievance_id == grievance_id,
            GrievanceWorkflowAudit.action_type == action_type,
            GrievanceWorkflowAudit.grievance_version == grievance_version,
        )
        if assignment_id is not None:
            stmt = stmt.where(GrievanceWorkflowAudit.assignment_id == assignment_id)
        stmt = stmt.order_by(GrievanceWorkflowAudit.occurred_at.asc(), GrievanceWorkflowAudit.id.asc()).limit(1)
        return one_or_none(self._session, stmt)

    def get_next_event_sequence(self, grievance_id: UUID) -> int:
        try:
            with self._session.no_autoflush:
                max_seq = self._session.execute(
                    select(func.coalesce(func.max(GrievanceEvent.event_sequence), 0))
                    .where(GrievanceEvent.grievance_id == grievance_id)
                ).scalar_one()
                return int(max_seq or 0) + 1
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_next_resolution_cycle(self, grievance_id: UUID) -> int:
        try:
            with self._session.no_autoflush:
                max_cycle = self._session.execute(
                    select(func.coalesce(func.max(GrievanceResolution.resolution_cycle), 0))
                    .where(GrievanceResolution.grievance_id == grievance_id)
                ).scalar_one()
                return int(max_cycle or 0) + 1
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def add_and_flush(self, model: object) -> None:
        try:
            self._session.add(model)
            self._session.flush()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Workflow persistence violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def flush(self) -> None:
        try:
            self._session.flush()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Workflow persistence violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def commit(self) -> None:
        try:
            self._session.commit()
        except IntegrityError as exc:
            raise RepositoryIntegrityError(
                "Workflow commit violates database integrity constraints."
            ) from exc
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def rollback(self) -> None:
        try:
            self._session.rollback()
        except SQLAlchemyError:
            pass


__all__ = [
    "AssignmentProjectionRow",
    "DepartmentWorkloadRow",
    "EligibleOfficerRow",
    "GrievanceWorkflowRepository",
    "ResolutionProjectionRow",
    "StaffMembershipSnapshot",
    "WorkflowAuditProjectionRow",
]
