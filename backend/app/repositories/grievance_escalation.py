from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, TypeVar
from uuid import UUID

from sqlalchemy import and_, exists, not_, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_event import GrievanceEvent
from ..models.grievance_escalation import (
    GrievanceEscalationHistory,
    GrievanceEscalationState,
)
from ..models.grievance_feedback import GrievanceFeedback, GrievanceReopening
from ..models.profile import Profile
from ..schemas.grievance import GrievanceStatus
from .pagination import (
    MAX_PAGE_SIZE,
    RepositoryIntegrityError,
    RepositoryValidationError,
    translate_sqlalchemy_error,
)

if TYPE_CHECKING:
    from ..intelligence.prediction.escalation import (
        AuthoritativeGrievance,
        EscalationReasonCode,
        EscalationRole,
        EscalationStatus,
        EscalationState,
        EscalationStage,
        EscalationTarget,
        EscalationTransition,
    )

_EnumT = TypeVar("_EnumT", bound=StrEnum)
_ACTIVE_STATUSES = (
    GrievanceStatus.SUBMITTED.value,
    GrievanceStatus.ASSIGNED.value,
    GrievanceStatus.IN_PROGRESS.value,
    GrievanceStatus.REOPENED.value,
)


class EscalationTransitionWriteResult(StrEnum):
    RECORDED = "RECORDED"
    DUPLICATE = "DUPLICATE"
    STALE_STATE = "STALE_STATE"


class EscalationGrievanceNotFoundError(LookupError):
    """The requested authoritative grievance does not exist."""


class EscalationStateNotFoundError(LookupError):
    """The requested escalation-state row does not exist."""


class EscalationDeadlineMismatchError(ValueError):
    """An attempted transition did not use the grievance's original timestamps."""


class EscalationTerminalGrievanceError(ValueError):
    """Terminal grievances cannot advance escalation state."""


class EscalationTransitionConflictError(RepositoryIntegrityError):
    """A transition key was reused with different or inconsistent transition data."""


class EscalationAssignmentError(RepositoryValidationError):
    """A transition target is not an active, authorized staff membership."""


@dataclass(frozen=True, slots=True)
class EscalationStateRecord:
    grievance_id: UUID
    current_stage: EscalationStage
    stage_entered_at: datetime
    state_version: int
    policy_version: str | None
    policy_revision: str | None
    target_user_id: UUID | None = field(repr=False)
    target_membership_id: UUID | None = field(repr=False)
    target_department_id: str | None
    escalation_level: int
    escalation_status: EscalationStatus
    escalation_rule: str | None
    window_start_at: datetime | None
    window_hours: int | None
    window_due_at: datetime | None
    manual_assignment_required: bool
    resolved_at: datetime | None


@dataclass(frozen=True, slots=True)
class _AuthoritativeGrievanceRecord:
    grievance_id: UUID
    status: GrievanceStatus
    submitted_at: datetime
    sla_due_at: datetime


@dataclass(frozen=True, slots=True)
class EscalationDueCandidate:
    grievance_id: UUID
    status: GrievanceStatus
    submitted_at: datetime
    sla_due_at: datetime
    dispute_event_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class _ValidatedTransition:
    trigger_type: str
    reason_code: EscalationReasonCode
    from_stage: EscalationStage
    to_stage: EscalationStage
    owner_role: EscalationRole


class GrievanceEscalationRepository:
    """E07 state/history access; transaction commit ownership remains external.

    Transition writes atomically update state and append history in a savepoint.
    This repository intentionally does not implement the separate notification
    intent port; staff-recipient and outbox contracts must be coordinated first.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_state(
        self,
        *,
        grievance_id: UUID,
        current_stage: EscalationStage | str,
        stage_entered_at: datetime,
        state_version: int,
        policy_version: str | None,
        policy_revision: str | None,
        target_user_id: UUID | None = None,
        target_membership_id: UUID | None = None,
        target_department_id: str | None = None,
        escalation_level: int | None = None,
        escalation_status: EscalationStatus | str = "ACTIVE",
        escalation_rule: str | None = None,
        window_start_at: datetime | None = None,
        window_hours: int | None = None,
        window_due_at: datetime | None = None,
        manual_assignment_required: bool = False,
        resolved_at: datetime | None = None,
    ) -> EscalationStateRecord:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")
        from ..intelligence.prediction.escalation import (
            EscalationStage,
            EscalationStatus,
        )

        stage = _coerce_enum(current_stage, EscalationStage, "current_stage")
        _require_aware_datetime(stage_entered_at, "stage_entered_at")
        if type(state_version) is not int or state_version < 1:
            raise RepositoryValidationError("state_version must be a positive integer.")
        _validate_optional_policy_pair(policy_version, policy_revision)
        if escalation_rule is not None and policy_version is None:
            raise RepositoryValidationError(
                "An applied escalation rule requires policy provenance."
            )
        escalation_level = (
            _stage_level(stage) if escalation_level is None else escalation_level
        )
        _validate_state_fields(
            stage=stage,
            escalation_level=escalation_level,
            escalation_status=escalation_status,
            target_user_id=target_user_id,
            target_membership_id=target_membership_id,
            target_department_id=target_department_id,
            escalation_rule=escalation_rule,
            window_start_at=window_start_at,
            window_hours=window_hours,
            window_due_at=window_due_at,
            manual_assignment_required=manual_assignment_required,
            resolved_at=resolved_at,
        )

        row = GrievanceEscalationState(
            grievance_id=grievance_id,
            current_stage=stage.value,
            stage_entered_at=stage_entered_at,
            state_version=state_version,
            policy_version=policy_version,
            policy_revision=policy_revision,
            target_user_id=target_user_id,
            target_membership_id=target_membership_id,
            target_department_id=target_department_id,
            escalation_level=escalation_level,
            escalation_status=EscalationStatus(escalation_status).value,
            escalation_rule=(
                escalation_rule.value
                if isinstance(escalation_rule, StrEnum)
                else escalation_rule
            ),
            window_start_at=window_start_at,
            window_hours=window_hours,
            window_due_at=window_due_at,
            manual_assignment_required=manual_assignment_required,
            resolved_at=resolved_at,
        )
        try:
            with self._session.begin_nested():
                self._session.add(row)
                self._session.flush()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return _state_record(row)

    def get_state(self, grievance_id: UUID) -> EscalationStateRecord | None:
        self._validate_grievance_id(grievance_id)
        statement = (
            select(GrievanceEscalationState)
            .where(GrievanceEscalationState.grievance_id == grievance_id)
            .execution_options(populate_existing=True)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.scalars(statement).first()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return _state_record(row) if row is not None else None

    def ensure_initial_state(
        self,
        *,
        grievance_id: UUID,
        stage_entered_at: datetime,
        policy_version: str,
        policy_revision: str,
    ) -> EscalationStateRecord | None:
        """Create the initial Duty Officer row once for an eligible grievance."""
        self._validate_grievance_id(grievance_id)
        _require_aware_datetime(stage_entered_at, "stage_entered_at")
        _validate_policy_identifier(policy_version, "policy_version")
        _validate_policy_identifier(policy_revision, "policy_revision")

        grievance = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=True,
        )
        if grievance is None or grievance.status.value not in _ACTIVE_STATUSES:
            return None

        existing = self.get_state(grievance_id)
        if existing is not None:
            return existing

        try:
            return self.create_state(
                grievance_id=grievance_id,
                current_stage="DUTY_OFFICER",
                stage_entered_at=stage_entered_at,
                state_version=1,
                policy_version=policy_version,
                policy_revision=policy_revision,
            )
        except RepositoryIntegrityError:
            # The primary key is the final arbiter if another initializer won
            # before this transaction acquired the grievance lock.
            existing = self.get_state(grievance_id)
            if existing is not None:
                return existing
            raise

    def resolve_target(
        self,
        *,
        department_id: str,
        owner_role: EscalationRole | str,
    ) -> EscalationTarget | None:
        """Lock and resolve the first active staff membership for this exact role."""
        from ..intelligence.prediction.escalation import (
            EscalationRole,
            EscalationTarget,
        )

        if (
            not isinstance(department_id, str)
            or not department_id
            or department_id != department_id.strip()
        ):
            raise RepositoryValidationError(
                "department_id must be nonblank trimmed text."
            )
        role = _coerce_enum(owner_role, EscalationRole, "owner_role")
        statement = (
            select(
                DepartmentMembership.id,
                DepartmentMembership.user_id,
                DepartmentMembership.department_id,
                DepartmentMembership.department_role,
            )
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .where(
                DepartmentMembership.department_id == department_id,
                DepartmentMembership.department_role == role.value,
                DepartmentMembership.is_active.is_(True),
                Profile.platform_role == "STAFF",
                Profile.is_active.is_(True),
            )
            .order_by(DepartmentMembership.id.asc())
            .limit(1)
            .with_for_update(of=DepartmentMembership)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.execute(statement).first()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        if row is None:
            return None
        return EscalationTarget(
            user_id=row.user_id,
            membership_id=row.id,
            department_id=row.department_id,
            owner_role=EscalationRole(row.department_role),
        )

    def load_and_lock_state(self, grievance_id: UUID) -> EscalationState:
        """Read escalation state with a row lock, inside the caller's transaction."""
        self._validate_grievance_id(grievance_id)
        statement = (
            select(GrievanceEscalationState)
            .where(GrievanceEscalationState.grievance_id == grievance_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        try:
            with self._session.no_autoflush:
                row = self._session.scalars(statement).first()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        if row is None:
            raise EscalationStateNotFoundError("Escalation state not found.")
        from ..intelligence.prediction.escalation import EscalationState

        record = _state_record(row)
        return EscalationState(
            grievance_id=record.grievance_id,
            current_stage=record.current_stage,
            state_version=record.state_version,
            status=record.escalation_status,
        )

    def load_authoritative_grievance(
        self,
        grievance_id: UUID,
    ) -> AuthoritativeGrievance | None:
        """Read status and the original SLA deadline from app.grievances."""
        self._validate_grievance_id(grievance_id)
        record = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=False,
        )
        if record is None:
            return None
        from ..intelligence.prediction.escalation import AuthoritativeGrievance

        return AuthoritativeGrievance(
            grievance_id=record.grievance_id,
            status=record.status,
            submitted_at=record.submitted_at,
            sla_due_at=record.sla_due_at,
        )

    def load_and_lock_authoritative_grievance(
        self,
        grievance_id: UUID,
    ) -> AuthoritativeGrievance | None:
        """Lock and read the authoritative grievance inside the caller transaction."""
        self._validate_grievance_id(grievance_id)
        record = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=True,
        )
        if record is None:
            return None
        from ..intelligence.prediction.escalation import AuthoritativeGrievance

        return AuthoritativeGrievance(
            grievance_id=record.grievance_id,
            status=record.status,
            submitted_at=record.submitted_at,
            sla_due_at=record.sla_due_at,
        )

    def _read_authoritative_grievance(
        self,
        grievance_id: UUID,
        *,
        lock_for_update: bool,
    ) -> _AuthoritativeGrievanceRecord | None:
        statement = select(
            Grievance.id,
            Grievance.status,
            Grievance.submitted_at,
            Grievance.sla_due_at,
        ).where(Grievance.id == grievance_id)
        if lock_for_update:
            statement = statement.with_for_update()
        try:
            with self._session.no_autoflush:
                row = self._session.execute(statement).first()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        if row is None:
            return None
        return _AuthoritativeGrievanceRecord(
            grievance_id=row.id,
            status=GrievanceStatus(row.status),
            submitted_at=row.submitted_at,
            sla_due_at=row.sla_due_at,
        )

    def list_due_candidates(
        self,
        *,
        limit: int,
        after_grievance_id: UUID | None = None,
    ) -> tuple[EscalationDueCandidate, ...]:
        """Page eligible nonterminal grievances, including legacy rows without state.

        Deadline eligibility is evaluated later against each grievance's active
        E01 effective policy. The returned SLA deadline remains authoritative
        source data and is not used to filter this scan.
        """
        from ..intelligence.prediction.escalation import EscalationStatus

        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise RepositoryValidationError(
                f"limit must be an integer between 1 and {MAX_PAGE_SIZE}."
            )
        if after_grievance_id is not None and not isinstance(after_grievance_id, UUID):
            raise RepositoryValidationError("after_grievance_id must be a UUID.")

        unhandled_dispute_event_id = (
            select(GrievanceEvent.id)
            .select_from(GrievanceEvent)
            .join(
                GrievanceReopening,
                and_(
                    GrievanceReopening.grievance_id == GrievanceEvent.grievance_id,
                    GrievanceReopening.reopened_at == GrievanceEvent.occurred_at,
                    GrievanceReopening.reopening_source == "RESOLUTION_DISPUTE",
                ),
            )
            .join(
                GrievanceFeedback,
                and_(
                    GrievanceFeedback.id == GrievanceReopening.related_feedback_id,
                    GrievanceFeedback.decision == "DISPUTE",
                ),
            )
            .where(
                GrievanceEvent.grievance_id == Grievance.id,
                GrievanceEvent.event_type == "REOPENED",
                GrievanceEvent.actor_type == "CITIZEN",
                GrievanceEvent.new_status == GrievanceStatus.REOPENED.value,
                not_(
                    exists(
                        select(1).where(
                            GrievanceEscalationHistory.source_event_id
                            == GrievanceEvent.id
                        )
                    )
                ),
            )
            .order_by(GrievanceEvent.event_sequence.asc(), GrievanceEvent.id.asc())
            .limit(1)
            .scalar_subquery()
        )
        statement = (
            select(
                Grievance.id,
                Grievance.status,
                Grievance.submitted_at,
                Grievance.sla_due_at,
                unhandled_dispute_event_id.label("dispute_event_id"),
            )
            .outerjoin(
                GrievanceEscalationState,
                GrievanceEscalationState.grievance_id == Grievance.id,
            )
            .where(
                Grievance.status.in_(_ACTIVE_STATUSES),
                or_(
                    GrievanceEscalationState.grievance_id.is_(None),
                    GrievanceEscalationState.escalation_status
                    == EscalationStatus.ACTIVE.value,
                ),
            )
            .order_by(Grievance.id.asc())
            .limit(limit)
        )
        if after_grievance_id is not None:
            statement = statement.where(Grievance.id > after_grievance_id)

        try:
            with self._session.no_autoflush:
                rows = self._session.execute(statement).all()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return tuple(
            EscalationDueCandidate(
                grievance_id=row.id,
                status=GrievanceStatus(row.status),
                submitted_at=row.submitted_at,
                sla_due_at=row.sla_due_at,
                dispute_event_id=row.dispute_event_id,
            )
            for row in rows
        )

    def record_transition(
        self,
        transition: EscalationTransition,
        *,
        outbox_id: UUID | None = None,
    ) -> EscalationTransitionWriteResult:
        """CAS the state and append its history atomically, without committing."""
        if outbox_id is not None and not isinstance(outbox_id, UUID):
            raise RepositoryValidationError("outbox_id must be a UUID.")
        values = _validate_transition(transition)
        grievance = self._read_authoritative_grievance(
            transition.grievance_id,
            lock_for_update=True,
        )
        if grievance is None:
            raise EscalationGrievanceNotFoundError("Grievance not found.")
        if grievance.status in (GrievanceStatus.RESOLVED, GrievanceStatus.CLOSED):
            raise EscalationTerminalGrievanceError(
                "Terminal grievances cannot advance escalation state."
            )
        if not self._same_database_timestamp(
            grievance.submitted_at,
            transition.original_submitted_at,
        ) or not self._same_database_timestamp(
            grievance.sla_due_at,
            transition.original_sla_due_at,
        ):
            raise EscalationDeadlineMismatchError(
                "Transition timestamps do not match the authoritative grievance."
            )

        existing = self._get_history_by_key(
            transition.grievance_id,
            transition.transition_key,
        )
        if existing is not None:
            return self._resolve_duplicate(
                existing,
                transition,
                values,
                expected_outbox_id=outbox_id,
            )
        self._validate_authorized_target(transition, values)

        history = GrievanceEscalationHistory(
            grievance_id=transition.grievance_id,
            trigger_type=values.trigger_type,
            reason_code=values.reason_code.value,
            source_event_id=transition.trigger_event_id,
            from_stage=values.from_stage.value,
            to_stage=values.to_stage.value,
            owner_role=values.owner_role.value,
            policy_version=transition.policy_version,
            policy_revision=transition.policy_revision,
            transition_key=transition.transition_key,
            transitioned_at=transition.transitioned_at,
            outbox_id=outbox_id,
            target_user_id=transition.target_user_id,
            target_membership_id=transition.target_membership_id,
            target_department_id=transition.target_department_id,
            escalation_level=transition.escalation_level,
            escalation_status=transition.escalation_status.value,
            escalation_rule=transition.escalation_rule.value,
            window_start_at=transition.window_start_at,
            window_hours=transition.window_hours,
            window_due_at=transition.window_due_at,
            manual_assignment_required=transition.manual_assignment_required,
        )
        try:
            with self._session.begin_nested():
                self._session.add(history)
                self._session.flush()
                result = self._session.execute(
                    update(GrievanceEscalationState)
                    .where(
                        GrievanceEscalationState.grievance_id
                        == transition.grievance_id,
                        GrievanceEscalationState.current_stage
                        == values.from_stage.value,
                        GrievanceEscalationState.state_version
                        == transition.expected_state_version,
                        GrievanceEscalationState.escalation_status
                        == "ACTIVE",
                    )
                    .values(
                        current_stage=values.to_stage.value,
                        stage_entered_at=transition.transitioned_at,
                        state_version=GrievanceEscalationState.state_version + 1,
                        policy_version=transition.policy_version,
                        policy_revision=transition.policy_revision,
                        target_user_id=transition.target_user_id,
                        target_membership_id=transition.target_membership_id,
                        target_department_id=transition.target_department_id,
                        escalation_level=transition.escalation_level,
                        escalation_status=transition.escalation_status.value,
                        escalation_rule=transition.escalation_rule.value,
                        window_start_at=transition.window_start_at,
                        window_hours=transition.window_hours,
                        window_due_at=transition.window_due_at,
                        manual_assignment_required=transition.manual_assignment_required,
                        resolved_at=None,
                    )
                    .execution_options(synchronize_session="fetch")
                )
                if result.rowcount != 1:
                    raise _StateCASMiss
        except _StateCASMiss:
            existing = self._get_history_by_key(
                transition.grievance_id,
                transition.transition_key,
            )
            if existing is not None:
                return self._resolve_duplicate(
                    existing,
                    transition,
                    values,
                    expected_outbox_id=outbox_id,
                )
            return EscalationTransitionWriteResult.STALE_STATE
        except IntegrityError as exc:
            existing = self._get_history_by_key(
                transition.grievance_id,
                transition.transition_key,
            )
            if existing is not None:
                return self._resolve_duplicate(
                    existing,
                    transition,
                    values,
                    expected_outbox_id=outbox_id,
                )
            raise translate_sqlalchemy_error(exc) from None
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return EscalationTransitionWriteResult.RECORDED

    def _validate_authorized_target(
        self,
        transition: EscalationTransition,
        values: _ValidatedTransition,
    ) -> None:
        if transition.target_user_id is None:
            return
        statement = (
            select(DepartmentMembership.id)
            .join(Profile, Profile.id == DepartmentMembership.user_id)
            .where(
                DepartmentMembership.id == transition.target_membership_id,
                DepartmentMembership.user_id == transition.target_user_id,
                DepartmentMembership.department_id
                == transition.effective_department_id,
                DepartmentMembership.department_role == values.owner_role.value,
                DepartmentMembership.is_active.is_(True),
                Profile.platform_role == "STAFF",
                Profile.is_active.is_(True),
            )
            .with_for_update(of=DepartmentMembership)
        )
        try:
            with self._session.no_autoflush:
                membership_id = self._session.scalar(statement)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        if membership_id is None:
            raise EscalationAssignmentError(
                "Transition target is no longer an active authorized staff membership."
            )

    def mark_resolved(
        self,
        *,
        grievance_id: UUID,
        expected_state_version: int,
        resolved_at: datetime,
    ) -> bool:
        """Mark a terminal grievance's E07 state resolved using version CAS."""
        self._validate_grievance_id(grievance_id)
        if type(expected_state_version) is not int or expected_state_version < 1:
            raise RepositoryValidationError(
                "expected_state_version must be a positive integer."
            )
        _require_aware_datetime(resolved_at, "resolved_at")
        grievance = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=True,
        )
        if grievance is None:
            raise EscalationGrievanceNotFoundError("Grievance not found.")
        if grievance.status not in (GrievanceStatus.RESOLVED, GrievanceStatus.CLOSED):
            raise RepositoryValidationError(
                "Only terminal grievances can resolve their E07 state."
            )

        try:
            with self._session.begin_nested():
                result = self._session.execute(
                    update(GrievanceEscalationState)
                    .where(
                        GrievanceEscalationState.grievance_id == grievance_id,
                        GrievanceEscalationState.state_version
                        == expected_state_version,
                        GrievanceEscalationState.escalation_status == "ACTIVE",
                    )
                    .values(
                        escalation_status="RESOLVED",
                        resolved_at=resolved_at,
                        state_version=GrievanceEscalationState.state_version + 1,
                    )
                    .execution_options(synchronize_session="fetch")
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return result.rowcount == 1

    def resolve_state_for_terminal_grievance(
        self,
        *,
        grievance_id: UUID,
        resolved_at: datetime,
    ) -> bool:
        """Resolve an initialized E07 state for a terminal grievance, without committing."""
        self._validate_grievance_id(grievance_id)
        _require_aware_datetime(resolved_at, "resolved_at")
        grievance = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=True,
        )
        if grievance is None:
            raise EscalationGrievanceNotFoundError("Grievance not found.")
        if grievance.status not in (GrievanceStatus.RESOLVED, GrievanceStatus.CLOSED):
            raise RepositoryValidationError(
                "Only terminal grievances can resolve their E07 state."
            )

        state = self.get_state(grievance_id)
        if state is None or state.escalation_status.value == "RESOLVED":
            return True
        if state.escalation_status.value != "ACTIVE":
            raise RepositoryValidationError("E07 state status is invalid.")
        return self.mark_resolved(
            grievance_id=grievance_id,
            expected_state_version=state.state_version,
            resolved_at=resolved_at,
        )

    def reactivate_state_for_reopened_grievance(
        self,
        *,
        grievance_id: UUID,
    ) -> bool:
        """Resume a resolved E07 state after reopening, preserving stage and history."""
        self._validate_grievance_id(grievance_id)
        grievance = self._read_authoritative_grievance(
            grievance_id,
            lock_for_update=True,
        )
        if grievance is None:
            raise EscalationGrievanceNotFoundError("Grievance not found.")
        if grievance.status != GrievanceStatus.REOPENED:
            raise RepositoryValidationError(
                "Only reopened grievances can reactivate their E07 state."
            )

        state = self.get_state(grievance_id)
        if state is None or state.escalation_status.value == "ACTIVE":
            return True
        if state.escalation_status.value != "RESOLVED":
            raise RepositoryValidationError("E07 state status is invalid.")

        try:
            with self._session.begin_nested():
                result = self._session.execute(
                    update(GrievanceEscalationState)
                    .where(
                        GrievanceEscalationState.grievance_id == grievance_id,
                        GrievanceEscalationState.state_version
                        == state.state_version,
                        GrievanceEscalationState.escalation_status == "RESOLVED",
                    )
                    .values(
                        escalation_status="ACTIVE",
                        resolved_at=None,
                        state_version=GrievanceEscalationState.state_version + 1,
                    )
                    .execution_options(synchronize_session="fetch")
                )
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        return result.rowcount == 1

    def _get_history_by_key(
        self,
        grievance_id: UUID,
        transition_key: str,
    ) -> GrievanceEscalationHistory | None:
        statement = (
            select(GrievanceEscalationHistory)
            .where(
                GrievanceEscalationHistory.grievance_id == grievance_id,
                GrievanceEscalationHistory.transition_key == transition_key,
            )
            .execution_options(populate_existing=True)
        )
        try:
            with self._session.no_autoflush:
                return self._session.scalars(statement).first()
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None

    def get_history_by_transition_key(
        self,
        grievance_id: UUID,
        transition_key: str,
    ) -> GrievanceEscalationHistory | None:
        """Read the immutable history row associated with one stable transition key."""
        self._validate_grievance_id(grievance_id)
        if not isinstance(transition_key, str) or not transition_key.strip():
            raise RepositoryValidationError("transition_key must be nonblank text.")
        return self._get_history_by_key(grievance_id, transition_key)

    def _resolve_duplicate(
        self,
        existing: GrievanceEscalationHistory,
        transition: EscalationTransition,
        values: _ValidatedTransition,
        *,
        expected_outbox_id: UUID | None,
    ) -> EscalationTransitionWriteResult:
        expected_fields = (
            existing.grievance_id == transition.grievance_id,
            existing.transition_key == transition.transition_key,
            existing.outbox_id == expected_outbox_id,
            existing.trigger_type == values.trigger_type,
            existing.reason_code == values.reason_code.value,
            existing.source_event_id == transition.trigger_event_id,
            existing.from_stage == values.from_stage.value,
            existing.to_stage == values.to_stage.value,
            existing.owner_role == values.owner_role.value,
            existing.policy_version == transition.policy_version,
            existing.policy_revision == transition.policy_revision,
            existing.target_user_id == transition.target_user_id,
            existing.target_membership_id == transition.target_membership_id,
            existing.target_department_id == transition.target_department_id,
            existing.escalation_level == transition.escalation_level,
            existing.escalation_status == transition.escalation_status.value,
            existing.escalation_rule == transition.escalation_rule.value,
            self._same_database_timestamp(
                existing.window_start_at,
                transition.window_start_at,
            ),
            existing.window_hours == transition.window_hours,
            self._same_database_timestamp(
                existing.window_due_at,
                transition.window_due_at,
            ),
            existing.manual_assignment_required
            == transition.manual_assignment_required,
        )
        if not all(expected_fields):
            raise EscalationTransitionConflictError(
                "Transition key already exists with different transition data."
            )
        statement = select(GrievanceEscalationState.state_version).where(
            GrievanceEscalationState.grievance_id == transition.grievance_id
        )
        try:
            with self._session.no_autoflush:
                state_version = self._session.scalar(statement)
        except SQLAlchemyError as exc:
            raise translate_sqlalchemy_error(exc) from None
        if (
            state_version is None
            or state_version <= transition.expected_state_version
        ):
            raise EscalationTransitionConflictError(
                "Transition history exists without its corresponding state advance."
            )
        return EscalationTransitionWriteResult.DUPLICATE

    def _same_database_timestamp(
        self,
        stored: datetime,
        supplied: datetime,
    ) -> bool:
        if stored.tzinfo is None or stored.utcoffset() is None:
            bind = self._session.get_bind()
            if (
                bind.dialect.name == "sqlite"
                and supplied.utcoffset() == timedelta(0)
            ):
                return stored == supplied.replace(tzinfo=None)
            return False
        if supplied.tzinfo is None or supplied.utcoffset() is None:
            return False
        return stored.astimezone(UTC) == supplied.astimezone(UTC)

    @staticmethod
    def _validate_grievance_id(grievance_id: UUID) -> None:
        if not isinstance(grievance_id, UUID):
            raise RepositoryValidationError("grievance_id must be a UUID.")


class _StateCASMiss(Exception):
    """Internal signal used to roll back the history insert savepoint."""


def _state_record(row: GrievanceEscalationState) -> EscalationStateRecord:
    from ..intelligence.prediction.escalation import (
        EscalationStage,
        EscalationStatus,
    )

    return EscalationStateRecord(
        grievance_id=row.grievance_id,
        current_stage=EscalationStage(row.current_stage),
        stage_entered_at=row.stage_entered_at,
        state_version=int(row.state_version),
        policy_version=row.policy_version,
        policy_revision=row.policy_revision,
        target_user_id=row.target_user_id,
        target_membership_id=row.target_membership_id,
        target_department_id=row.target_department_id,
        escalation_level=int(row.escalation_level),
        escalation_status=EscalationStatus(row.escalation_status),
        escalation_rule=row.escalation_rule,
        window_start_at=row.window_start_at,
        window_hours=row.window_hours,
        window_due_at=row.window_due_at,
        manual_assignment_required=row.manual_assignment_required,
        resolved_at=row.resolved_at,
    )


def _stage_level(stage: EscalationStage) -> int:
    return {
        "DUTY_OFFICER": 1,
        "SUPERVISOR": 2,
        "SENIOR_OFFICER": 3,
        "HUMAN_INTERVENTION": 4,
    }[stage.value]


def _validate_state_fields(
    *,
    stage: EscalationStage,
    escalation_level: int,
    escalation_status: EscalationStatus | str,
    target_user_id: UUID | None,
    target_membership_id: UUID | None,
    target_department_id: str | None,
    escalation_rule: str | None,
    window_start_at: datetime | None,
    window_hours: int | None,
    window_due_at: datetime | None,
    manual_assignment_required: bool,
    resolved_at: datetime | None,
) -> None:
    from ..intelligence.prediction.escalation import (
        EscalationRule,
        EscalationStatus,
    )

    if type(escalation_level) is not int or escalation_level != _stage_level(stage):
        raise RepositoryValidationError(
            "escalation_level must match the current stage."
        )
    try:
        status = EscalationStatus(escalation_status)
    except (TypeError, ValueError):
        raise RepositoryValidationError("escalation_status is not supported.") from None
    if type(manual_assignment_required) is not bool:
        raise RepositoryValidationError(
            "manual_assignment_required must be a boolean."
        )
    if (target_user_id is None) != (target_membership_id is None):
        raise RepositoryValidationError(
            "target_user_id and target_membership_id must be set together."
        )
    if target_user_id is not None and (
        not isinstance(target_user_id, UUID)
        or not isinstance(target_membership_id, UUID)
    ):
        raise RepositoryValidationError("Staff target IDs must be UUIDs.")
    if stage in ("SUPERVISOR", "SENIOR_OFFICER") and target_user_id is None:
        raise RepositoryValidationError(
            "Supervisor and senior-officer state requires a resolved staff target."
        )
    if stage == "HUMAN_INTERVENTION" and not manual_assignment_required:
        raise RepositoryValidationError(
            "Human-intervention state requires manual assignment."
        )
    if target_department_id is not None:
        _validate_policy_identifier(target_department_id, "target_department_id")
        if not manual_assignment_required or target_user_id is not None:
            raise RepositoryValidationError(
                "target_department_id is allowed only for an unresolved manual assignment."
            )
    if (status == EscalationStatus.ACTIVE) != (resolved_at is None):
        raise RepositoryValidationError(
            "resolved_at must be present only when escalation_status is RESOLVED."
        )
    if resolved_at is not None:
        _require_aware_datetime(resolved_at, "resolved_at")

    fields = (escalation_rule, window_start_at, window_hours, window_due_at)
    if all(value is None for value in fields):
        return
    if any(value is None for value in fields):
        raise RepositoryValidationError(
            "Escalation rule and all window fields must be set together."
        )
    try:
        EscalationRule(escalation_rule)
    except (TypeError, ValueError):
        raise RepositoryValidationError("escalation_rule is not supported.") from None
    _require_aware_datetime(window_start_at, "window_start_at")
    _require_aware_datetime(window_due_at, "window_due_at")
    if type(window_hours) is not int or window_hours < 0:
        raise RepositoryValidationError("window_hours must be a non-negative integer.")
    if window_due_at != window_start_at + timedelta(hours=window_hours):
        raise RepositoryValidationError(
            "window_due_at must match the recorded window start and duration."
        )


def _coerce_enum(value: object, enum_type: type[_EnumT], name: str) -> _EnumT:
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        raise RepositoryValidationError(f"{name} is not supported.") from None


def _require_aware_datetime(value: object, name: str) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise RepositoryValidationError(f"{name} must be timezone-aware.")


def _validate_optional_policy_pair(
    policy_version: str | None,
    policy_revision: str | None,
) -> None:
    if policy_version is None and policy_revision is None:
        return
    if policy_version is None or policy_revision is None:
        raise RepositoryValidationError(
            "policy_version and policy_revision must both be present or absent."
        )
    _validate_policy_identifier(policy_version, "policy_version")
    _validate_policy_identifier(policy_revision, "policy_revision")


def _validate_policy_identifier(value: str, name: str) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise RepositoryValidationError(
            f"{name} must be nonblank trimmed text."
        )


def _validate_transition(
    transition: EscalationTransition,
) -> _ValidatedTransition:
    from ..intelligence.prediction.escalation import (
        EscalationReasonCode,
        EscalationRule,
        EscalationRole,
        EscalationStatus,
        EscalationStage,
        EscalationTransition,
    )

    if not isinstance(transition, EscalationTransition):
        raise RepositoryValidationError("transition must be an E07 transition.")
    if not isinstance(transition.grievance_id, UUID):
        raise RepositoryValidationError("grievance_id must be a UUID.")
    if (
        not isinstance(transition.transition_key, str)
        or not transition.transition_key
        or transition.transition_key != transition.transition_key.strip()
        or len(transition.transition_key) > 255
    ):
        raise RepositoryValidationError(
            "transition_key must be nonblank trimmed text of at most 255 characters."
        )
    if (
        type(transition.expected_state_version) is not int
        or transition.expected_state_version < 1
    ):
        raise RepositoryValidationError(
            "expected_state_version must be a positive integer."
        )
    from_stage = _coerce_enum(
        transition.from_stage,
        EscalationStage,
        "from_stage",
    )
    to_stage = _coerce_enum(transition.to_stage, EscalationStage, "to_stage")
    stage_advance = {
        EscalationStage.DUTY_OFFICER: EscalationStage.SUPERVISOR,
        EscalationStage.SUPERVISOR: EscalationStage.SENIOR_OFFICER,
        EscalationStage.SENIOR_OFFICER: EscalationStage.HUMAN_INTERVENTION,
    }
    if stage_advance.get(from_stage) != to_stage and not (
        to_stage == EscalationStage.HUMAN_INTERVENTION
        and transition.manual_assignment_required is True
    ):
        raise RepositoryValidationError(
            "Only adjacent stages or explicit manual human intervention are allowed."
        )
    reason_code = _coerce_enum(
        transition.reason_code,
        EscalationReasonCode,
        "reason_code",
    )
    deadline_reasons = {
        EscalationReasonCode.SLA_DEADLINE_MISSED,
        EscalationReasonCode.SUPERVISOR_WINDOW_ELAPSED,
        EscalationReasonCode.SENIOR_OFFICER_WINDOW_ELAPSED,
    }
    if (
        reason_code not in deadline_reasons
        and reason_code != EscalationReasonCode.CITIZEN_DISPUTE
    ):
        raise RepositoryValidationError("reason_code is not persistable.")
    owner_role = _coerce_enum(
        transition.owner_role,
        EscalationRole,
        "owner_role",
    )
    if owner_role.value != to_stage.value:
        raise RepositoryValidationError("owner_role must match to_stage.")
    if type(transition.manual_assignment_required) is not bool:
        raise RepositoryValidationError(
            "manual_assignment_required must be a boolean."
        )
    if (transition.target_user_id is None) != (
        transition.target_membership_id is None
    ):
        raise RepositoryValidationError(
            "target_user_id and target_membership_id must be set together."
        )
    if transition.target_user_id is not None and (
        not isinstance(transition.target_user_id, UUID)
        or not isinstance(transition.target_membership_id, UUID)
    ):
        raise RepositoryValidationError("Staff target IDs must be UUIDs.")
    if to_stage in (EscalationStage.SUPERVISOR, EscalationStage.SENIOR_OFFICER):
        if (
            transition.target_user_id is None
            or transition.manual_assignment_required
            or transition.target_department_id is not None
        ):
            raise RepositoryValidationError(
                "Staff owner stages require a resolved membership target."
            )
    elif (
        transition.target_user_id is not None
        or not transition.manual_assignment_required
    ):
        raise RepositoryValidationError(
            "Human intervention requires explicit manual assignment and no staff target."
        )
    if transition.target_department_id is not None:
        _validate_policy_identifier(
            transition.target_department_id,
            "target_department_id",
        )
        if (
            transition.target_department_id != transition.effective_department_id
            or transition.target_user_id is not None
        ):
            raise RepositoryValidationError(
                "Department fallback must match the effective policy department."
            )
    if not isinstance(transition.effective_department_id, str):
        raise RepositoryValidationError(
            "effective_department_id must be a string."
        )
    _validate_policy_identifier(
        transition.effective_department_id,
        "effective_department_id",
    )
    if reason_code == EscalationReasonCode.CITIZEN_DISPUTE:
        if not isinstance(transition.trigger_event_id, UUID):
            raise RepositoryValidationError(
                "A citizen-dispute transition requires a source event UUID."
            )
        trigger_type = "CITIZEN_DISPUTE"
    else:
        if transition.trigger_event_id is not None:
            raise RepositoryValidationError(
                "A missed-deadline transition cannot have a source event."
            )
        trigger_type = "MISSED_DEADLINE"
    _validate_policy_identifier(transition.policy_version, "policy_version")
    _validate_policy_identifier(transition.policy_revision, "policy_revision")
    if type(transition.escalation_level) is not int or (
        transition.escalation_level != _stage_level(to_stage)
    ):
        raise RepositoryValidationError(
            "escalation_level must match the target stage."
        )
    try:
        rule = EscalationRule(transition.escalation_rule)
        escalation_status = EscalationStatus(transition.escalation_status)
    except (TypeError, ValueError):
        raise RepositoryValidationError(
            "Escalation rule or status is not supported."
        ) from None
    if escalation_status != EscalationStatus.ACTIVE:
        raise RepositoryValidationError(
            "New stage transitions must remain active."
        )
    expected_rules = {
        EscalationReasonCode.CITIZEN_DISPUTE: EscalationRule.CITIZEN_DISPUTE,
        EscalationReasonCode.SLA_DEADLINE_MISSED: EscalationRule.SUPERVISOR_WINDOW,
        EscalationReasonCode.SUPERVISOR_WINDOW_ELAPSED: (
            EscalationRule.SENIOR_OFFICER_WINDOW
        ),
        EscalationReasonCode.SENIOR_OFFICER_WINDOW_ELAPSED: (
            EscalationRule.HUMAN_INTERVENTION_WINDOW
        ),
    }
    if expected_rules[reason_code] != rule:
        raise RepositoryValidationError(
            "escalation_rule does not match the transition reason."
        )
    _require_aware_datetime(
        transition.original_submitted_at,
        "original_submitted_at",
    )
    _require_aware_datetime(
        transition.original_sla_due_at,
        "original_sla_due_at",
    )
    _require_aware_datetime(transition.transitioned_at, "transitioned_at")
    _require_aware_datetime(transition.effective_deadline, "effective_deadline")
    if transition.effective_deadline <= transition.original_submitted_at:
        raise RepositoryValidationError(
            "effective_deadline must follow grievance submission."
        )
    _require_aware_datetime(transition.window_start_at, "window_start_at")
    _require_aware_datetime(transition.window_due_at, "window_due_at")
    if type(transition.window_hours) is not int or transition.window_hours < 0:
        raise RepositoryValidationError("window_hours must be a non-negative integer.")
    if (
        transition.window_due_at
        != transition.window_start_at + timedelta(hours=transition.window_hours)
    ):
        raise RepositoryValidationError(
            "window_due_at must match the recorded window start and duration."
        )
    return _ValidatedTransition(
        trigger_type=trigger_type,
        reason_code=reason_code,
        from_stage=from_stage,
        to_stage=to_stage,
        owner_role=owner_role,
    )
