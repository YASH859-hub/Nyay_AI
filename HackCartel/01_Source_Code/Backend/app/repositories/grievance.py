from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.category import GrievanceCategory
from ..models.department import Department
from ..models.grievance import Grievance
from ..models.live_policy import GrievanceEffectivePolicy
from ._support import one_or_none
from .pagination import (
    PaginatedResult,
    PaginationRequest,
    RepositoryIntegrityError,
    RepositoryValidationError,
    execute_projected_page,
    translate_sqlalchemy_error,
)


@dataclass(frozen=True, slots=True)
class GrievanceProjectionRow:
    """Column-projected grievance row joined with category & department metadata."""

    id: UUID
    tracking_number: str
    title: str
    description: str
    original_language: str
    category_id: str
    category_name: str
    subcategory_name: str
    department_id: str
    department_name: str
    taluka_name: str
    location_description: str | None
    status: str
    priority: str
    sla_days: int
    sla_due_at: datetime
    is_sensitive: bool
    identity_hiding: bool
    auto_resolution_allowed: bool
    submission_channel: str
    submitted_at: datetime
    updated_at: datetime
    version: int
    idempotency_key: UUID | None
    request_fingerprint: str | None
    current_category_sensitive: bool
    current_category_identity_hiding: bool
    current_category_auto_resolution_allowed: bool
    effective_sla_days: int | None = None
    effective_sla_due_at: datetime | None = None
    effective_policy_version: str | None = None
    effective_human_review_required: bool | None = None
    effective_identity_protected: bool | None = None
    effective_auto_resolution_eligible: bool | None = None

    @property
    def resolved_sla_days(self) -> int:
        return (
            int(self.effective_sla_days)
            if self.effective_sla_days is not None
            else int(self.sla_days)
        )

    @property
    def resolved_sla_due_at(self) -> datetime:
        return (
            self.effective_sla_due_at
            if self.effective_sla_due_at is not None
            else self.sla_due_at
        )

    def __repr__(self) -> str:
        return (
            f"GrievanceProjectionRow(id={self.id!r}, "
            f"department_id={self.department_id!r}, "
            f"status={self.status!r})"
        )

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class CitizenGrievanceFilters:
    status: str | None = None
    category_id: str | None = None
    submitted_from: datetime | None = None
    submitted_to: datetime | None = None


@dataclass(frozen=True, slots=True)
class StaffGrievanceFilters:
    department_id: str | None = None
    status: str | None = None
    category_id: str | None = None
    priority: str | None = None
    overdue: bool | None = None


def _build_projection_columns(*, include_effective_policy: bool = False):
    base = (
        Grievance.id,
        Grievance.tracking_number,
        Grievance.title,
        Grievance.description,
        Grievance.original_language,
        Grievance.category_id,
        GrievanceCategory.category,
        GrievanceCategory.subcategory,
        Grievance.department_id,
        Department.department_name,
        Grievance.taluka_name,
        Grievance.location_description,
        Grievance.status,
        Grievance.priority,
        Grievance.sla_days,
        Grievance.sla_due_at,
        Grievance.is_sensitive,
        Grievance.identity_hiding,
        Grievance.auto_resolution_allowed,
        Grievance.submission_channel,
        Grievance.submitted_at,
        Grievance.updated_at,
        Grievance.version,
        Grievance.idempotency_key,
        Grievance.request_fingerprint,
        GrievanceCategory.sensitive,
        GrievanceCategory.identity_hiding,
        GrievanceCategory.auto_resolution_allowed,
    )
    if not include_effective_policy:
        return base
    return base + (
        GrievanceEffectivePolicy.effective_sla_days,
        GrievanceEffectivePolicy.effective_deadline,
        GrievanceEffectivePolicy.policy_version,
        GrievanceEffectivePolicy.human_review_required,
        GrievanceEffectivePolicy.identity_protected,
        GrievanceEffectivePolicy.auto_resolution_eligible,
    )


def _row_to_projection(*values) -> GrievanceProjectionRow:
    return GrievanceProjectionRow(*values)


def _classify_integrity_constraint(
    exc: IntegrityError,
) -> Literal["tracking_number", "idempotency_key", "other"]:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name == "grievances_tracking_number_key":
        return "tracking_number"
    if constraint_name == "grievances_citizen_idempotency_key":
        return "idempotency_key"
    text_msg = str(orig or exc).casefold()
    if "tracking_number" in text_msg:
        return "tracking_number"
    if "idempotency" in text_msg or ("citizen_id" in text_msg and "idempotency_key" in text_msg):
        return "idempotency_key"
    return "other"


class GrievanceRepository:
    """Repository for app.grievances with explicit ownership/department scoping."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._has_effective_policy_table: bool | None = None

    def _effective_policy_table_present(self) -> bool:
        if self._has_effective_policy_table is None:
            try:
                reg = self._session.execute(
                    text("SELECT pg_catalog.to_regclass('app.grievance_effective_policies')")
                ).scalar_one_or_none()
                self._has_effective_policy_table = reg is not None
            except Exception:
                self._has_effective_policy_table = False
        return bool(self._has_effective_policy_table)

    def _base_joined_select(self):
        use_eff = self._effective_policy_table_present()
        stmt = (
            select(*_build_projection_columns(include_effective_policy=use_eff))
            .join(
                GrievanceCategory,
                GrievanceCategory.category_id == Grievance.category_id,
            )
            .join(
                Department,
                Department.department_id == Grievance.department_id,
            )
        )
        if use_eff:
            stmt = stmt.outerjoin(
                GrievanceEffectivePolicy,
                GrievanceEffectivePolicy.grievance_id == Grievance.id,
            )
        return stmt

    def get_by_citizen_and_idempotency_key(
        self,
        citizen_id: UUID,
        idempotency_key: UUID,
    ) -> GrievanceProjectionRow | None:
        if not isinstance(citizen_id, UUID) or not isinstance(idempotency_key, UUID):
            raise RepositoryValidationError("citizen_id and idempotency_key must be UUIDs.")
        stmt = (
            self._base_joined_select()
            .where(
                Grievance.citizen_id == citizen_id,
                Grievance.idempotency_key == idempotency_key,
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                return _row_to_projection(*row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def create_grievance(
        self,
        *,
        tracking_number: str,
        citizen_id: UUID,
        title: str,
        description: str,
        original_language: str,
        category_id: str,
        department_id: str,
        taluka_name: str,
        location_description: str | None,
        status: str,
        priority: str,
        sla_days: int,
        sla_due_at: datetime,
        is_sensitive: bool,
        identity_hiding: bool,
        auto_resolution_allowed: bool,
        submission_channel: str,
        idempotency_key: UUID,
        request_fingerprint: str,
        submitted_at: datetime,
    ) -> tuple[Literal["created", "tracking_collision", "idempotency_collision"], Grievance | None]:
        grievance = Grievance(
            tracking_number=tracking_number,
            citizen_id=citizen_id,
            title=title,
            description=description,
            original_language=original_language,
            category_id=category_id,
            department_id=department_id,
            taluka_name=taluka_name,
            location_description=location_description,
            status=status,
            priority=priority,
            sla_days=sla_days,
            sla_due_at=sla_due_at,
            is_sensitive=is_sensitive,
            identity_hiding=identity_hiding,
            auto_resolution_allowed=auto_resolution_allowed,
            submission_channel=submission_channel,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
            submitted_at=submitted_at,
            created_at=submitted_at,
            updated_at=submitted_at,
            version=1,
        )
        try:
            with self._session.begin_nested():
                self._session.add(grievance)
                self._session.flush()
            return "created", grievance
        except IntegrityError as exc:
            kind = _classify_integrity_constraint(exc)
            if kind == "tracking_number":
                return "tracking_collision", None
            if kind == "idempotency_key":
                return "idempotency_collision", None
            raise RepositoryIntegrityError(
                "Grievance violates database integrity constraints."
            ) from None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_for_citizen_by_id(
        self,
        citizen_id: UUID,
        grievance_id: UUID,
    ) -> GrievanceProjectionRow | None:
        if not isinstance(citizen_id, UUID) or not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("citizen_id and grievance_id must be UUIDs.")
        stmt = (
            self._base_joined_select()
            .where(
                Grievance.id == grievance_id,
                Grievance.citizen_id == citizen_id,
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                return _row_to_projection(*row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_for_citizen_by_tracking_number(
        self,
        citizen_id: UUID,
        tracking_number: str,
    ) -> GrievanceProjectionRow | None:
        if not isinstance(citizen_id, UUID):
            raise RepositoryValidationError("citizen_id must be a UUID.")
        stmt = (
            self._base_joined_select()
            .where(
                Grievance.tracking_number == tracking_number,
                Grievance.citizen_id == citizen_id,
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                return _row_to_projection(*row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_for_citizen(
        self,
        citizen_id: UUID,
        *,
        filters: CitizenGrievanceFilters | None = None,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceProjectionRow]:
        if not isinstance(citizen_id, UUID):
            raise RepositoryValidationError("citizen_id must be a UUID.")
        conditions = [Grievance.citizen_id == citizen_id]
        if filters is not None:
            if filters.status is not None:
                conditions.append(Grievance.status == filters.status)
            if filters.category_id is not None:
                conditions.append(Grievance.category_id == filters.category_id)
            if filters.submitted_from is not None:
                conditions.append(Grievance.submitted_at >= filters.submitted_from)
            if filters.submitted_to is not None:
                conditions.append(Grievance.submitted_at <= filters.submitted_to)

        where_clause = and_(*conditions)
        stmt = (
            self._base_joined_select()
            .where(where_clause)
            .order_by(Grievance.submitted_at.desc(), Grievance.id.desc())
        )
        count_stmt = select(func.count()).select_from(Grievance).where(where_clause)
        return execute_projected_page(
            self._session,
            stmt,
            count_stmt,
            pagination or PaginationRequest(),
            _row_to_projection,
        )

    def list_active_for_incident_matching(
        self,
        *,
        since_utc: datetime,
        authorized_department_ids: frozenset[str] | None = None,
        taluka_name: str | None = None,
        category_id: str | None = None,
        limit: int = 50,
    ) -> tuple[GrievanceProjectionRow, ...]:
        """Return bounded non-sensitive active grievances for Agent 04 cluster review."""
        if authorized_department_ids is not None and not authorized_department_ids:
            return ()
        if type(limit) is not int or limit < 1 or limit > 100:
            raise RepositoryValidationError("limit must be an integer between 1 and 100.")
        conditions = [
            Grievance.status.in_(("SUBMITTED", "ASSIGNED", "IN_PROGRESS", "REOPENED")),
            Grievance.submitted_at >= since_utc,
            Grievance.is_sensitive.is_(False),
            Grievance.identity_hiding.is_(False),
            GrievanceCategory.sensitive.is_(False),
            GrievanceCategory.identity_hiding.is_(False),
        ]
        if authorized_department_ids is not None:
            conditions.append(
                Grievance.department_id.in_(sorted(authorized_department_ids))
            )
        if taluka_name is not None and taluka_name.strip():
            conditions.append(
                func.lower(func.btrim(Grievance.taluka_name))
                == taluka_name.strip().lower()
            )
        if category_id is not None and category_id.strip():
            conditions.append(Grievance.category_id == category_id.strip())

        stmt = (
            self._base_joined_select()
            .where(and_(*conditions))
            .order_by(Grievance.submitted_at.desc(), Grievance.id.desc())
            .limit(limit)
        )
        try:
            with self._session.no_autoflush:
                rows = self._session.execute(stmt).all()
                return tuple(_row_to_projection(*row) for row in rows)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_for_staff_departments(
        self,
        authorized_department_ids: frozenset[str],
        grievance_id: UUID,
    ) -> GrievanceProjectionRow | None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        if not authorized_department_ids:
            return None
        stmt = (
            self._base_joined_select()
            .where(
                Grievance.id == grievance_id,
                Grievance.department_id.in_(sorted(authorized_department_ids)),
            )
            .limit(1)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(stmt).first()
                return _row_to_projection(*row) if row is not None else None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def list_for_staff_departments(
        self,
        authorized_department_ids: frozenset[str],
        *,
        filters: StaffGrievanceFilters | None = None,
        now: datetime,
        pagination: PaginationRequest | None = None,
    ) -> PaginatedResult[GrievanceProjectionRow]:
        if not authorized_department_ids:
            raise RepositoryValidationError("At least one authorized department is required.")
        conditions = [Grievance.department_id.in_(sorted(authorized_department_ids))]
        if filters is not None:
            if filters.department_id is not None:
                if filters.department_id not in authorized_department_ids:
                    raise RepositoryValidationError(
                        "Requested department is outside authorized departments."
                    )
                conditions.append(Grievance.department_id == filters.department_id)
            if filters.status is not None:
                conditions.append(Grievance.status == filters.status)
            if filters.category_id is not None:
                conditions.append(Grievance.category_id == filters.category_id)
            if filters.priority is not None:
                conditions.append(Grievance.priority == filters.priority)
            use_eff = self._effective_policy_table_present()
            effective_due_expr = (
                func.coalesce(GrievanceEffectivePolicy.effective_deadline, Grievance.sla_due_at)
                if use_eff
                else Grievance.sla_due_at
            )
            if filters.overdue is True:
                conditions.append(
                    and_(
                        Grievance.status.notin_(("RESOLVED", "CLOSED")),
                        effective_due_expr < now,
                    )
                )
            elif filters.overdue is False:
                conditions.append(
                    or_(
                        Grievance.status.in_(("RESOLVED", "CLOSED")),
                        effective_due_expr >= now,
                    )
                )

        where_clause = and_(*conditions)
        stmt = (
            self._base_joined_select()
            .where(where_clause)
            .order_by(Grievance.submitted_at.desc(), Grievance.id.desc())
        )
        count_from = Grievance
        if self._effective_policy_table_present():
            count_stmt = (
                select(func.count())
                .select_from(count_from)
                .outerjoin(
                    GrievanceEffectivePolicy,
                    GrievanceEffectivePolicy.grievance_id == Grievance.id,
                )
                .where(where_clause)
            )
        else:
            count_stmt = select(func.count()).select_from(count_from).where(where_clause)
        return execute_projected_page(
            self._session,
            stmt,
            count_stmt,
            pagination or PaginationRequest(),
            _row_to_projection,
        )

    def citizen_owns_grievance(
        self,
        citizen_id: UUID,
        grievance_id: UUID,
    ) -> bool:
        if not isinstance(citizen_id, UUID) or not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("citizen_id and grievance_id must be UUIDs.")
        stmt = select(Grievance.id).where(
            Grievance.id == grievance_id,
            Grievance.citizen_id == citizen_id,
        )
        return one_or_none(self._session, stmt.limit(1)) is not None

    def commit(self) -> None:
        try:
            self._session.commit()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def rollback(self) -> None:
        try:
            self._session.rollback()
        except SQLAlchemyError:
            pass
