"""Database-backed application service for Extension 06 recurring hotspots."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..intelligence.incidents.hotspots import (
    HotspotAnalysisResult,
    analyze_recurring_hotspots,
)
from ..intelligence.incidents.similarity import normalize_identifier
from ..models.category import GrievanceCategory
from ..models.department_membership import DepartmentMembership
from ..models.grievance import Grievance
from ..models.grievance_workflow import GrievanceResolution
from ..models.history import HistoricalGrievance
from ..models.profile import Profile
from ..policies.live import LivePolicyResolverPort
from ..schemas.auth import AuthenticatedUserContext
from ..schemas.hotspots import (
    CrossCategoryLinkSchema,
    GrievanceReferenceSchema,
    HotspotAnalysisResponse,
    IncidentEpisodeSchema,
    PreventiveInspectionSchema,
    RootCauseHypothesisSchema,
)
from ..schemas.identity import DepartmentRole, PlatformRole
from .authorization import AuthorizationError, AuthorizationService
from .exceptions import GrievanceUnavailableError, ServiceValidationError


_EXTRA_NANDED_LOCALITIES: tuple[str, ...] = (
    "Shivaji Nagar",
    "Vishnupuri",
    "Vazirabad",
    "Wazirabad",
    "CIDCO",
    "Taroda",
    "Bhagya Nagar",
    "Workshop Corner",
    "New Mondha",
    "Old Mondha",
    "Itwara",
    "Railway Station Road",
    "Hadgaon Bus Stand",
)

_LOCALITY_PREPOSITION_RE = re.compile(
    r"\b(?:near|in|at|around|opposite|beside)\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2})"
)
_LOCALITY_STOPWORDS = frozenset(
    {"nanded", "maharashtra", "road", "main", "street", "lane", "area", "district", "morning", "evening"}
)


def _infer_locality_from_text(
    location_description: str | None,
    title: str | None,
    description: str | None,
    known_localities: tuple[str, ...],
) -> str | None:
    """Resolve canonical locality from location_description, falling back to title/description."""
    raw_loc = (location_description or "").strip()
    haystack_parts = [p for p in (raw_loc, title or "", description or "") if p.strip()]
    if not haystack_parts:
        return None

    # 1. Check canonical known localities (longest first so "Shivaji Nagar" beats shorter tokens)
    for part in haystack_parts:
        lower_part = part.casefold()
        for loc in known_localities:
            if re.search(rf"\b{re.escape(loc.casefold())}\b", lower_part):
                return loc

    # 2. Keep explicit location_description if provided
    if raw_loc:
        return raw_loc

    # 3. Extract capitalized place phrase after near/in/at from title/description
    for part in (title or "", description or ""):
        for match in _LOCALITY_PREPOSITION_RE.finditer(part):
            candidate = match.group(1).strip()
            tokens = [t.casefold() for t in candidate.split()]
            if tokens and not all(t in _LOCALITY_STOPWORDS for t in tokens):
                return candidate
    return None


class HotspotAnalyticsService:
    """Authorized read-only service running E06 hotspot analysis over PostgreSQL data.

    Always enforces department scope and non-sensitive category master predicates
    at the SQL level BEFORE hotspot grouping, and re-applies deterministic fail-closed
    filtering inside ``analyze_recurring_hotspots``.
    """

    def __init__(
        self,
        session: Session,
        *,
        policy_resolver: LivePolicyResolverPort | None = None,
    ) -> None:
        self._session = session
        self._policy = policy_resolver

    def _verified_allowed_departments(
        self,
        current_user: AuthenticatedUserContext,
    ) -> frozenset[str] | None:
        active = AuthorizationService.require_active(current_user)
        AuthorizationService.require_staff(active, allow_admin=True)
        profile = (
            self._session.execute(select(Profile).where(Profile.id == active.user_id))
            .scalars()
            .first()
        )
        if profile is None or not profile.is_active:
            raise AuthorizationError("Authenticated account is inactive or missing.")
        if profile.platform_role == PlatformRole.ADMIN.value:
            return None
        if profile.platform_role != PlatformRole.STAFF.value:
            raise AuthorizationError("Staff or administrator permissions are required.")
        rows = (
            self._session.execute(
                select(DepartmentMembership.department_id).where(
                    DepartmentMembership.user_id == active.user_id,
                    DepartmentMembership.is_active.is_(True),
                    DepartmentMembership.department_role.in_(
                        (DepartmentRole.OFFICER.value, DepartmentRole.SUPERVISOR.value)
                    ),
                )
            )
            .scalars()
            .all()
        )
        allowed = frozenset(str(d).strip().upper() for d in rows if str(d).strip())
        if not allowed:
            raise AuthorizationError("Active department membership is required.")
        return allowed

    def analyze(
        self,
        current_user: AuthenticatedUserContext,
        *,
        taluka_name: str | None = None,
        category_id: str | None = None,
        episode_window_days: int = 14,
        recurrence_gap_days: int = 15,
        min_hotspot_episodes: int = 2,
        include_history: bool = True,
        limit: int = 500,
    ) -> HotspotAnalysisResponse:
        if min_hotspot_episodes < 2 or episode_window_days < 1 or recurrence_gap_days < 1:
            raise ServiceValidationError(
                "episode_window_days >= 1, recurrence_gap_days >= 1, and min_hotspot_episodes >= 2 are required."
            )
        bounded_limit = max(1, min(limit, 1000))
        clean_taluka = taluka_name.strip() if isinstance(taluka_name, str) and taluka_name.strip() else None
        clean_taluka_norm = normalize_identifier(clean_taluka) if clean_taluka else None
        clean_cat = category_id.strip().upper() if isinstance(category_id, str) and category_id.strip() else None

        try:
            allowed_depts = self._verified_allowed_departments(current_user)

            # Query current master restricted categories directly from PostgreSQL
            restricted_rows = (
                self._session.execute(
                    select(GrievanceCategory.category_id).where(
                        (GrievanceCategory.sensitive.is_(True))
                        | (GrievanceCategory.identity_hiding.is_(True))
                    )
                )
                .scalars()
                .all()
            )
            restricted_cats = frozenset(str(c).strip().upper() for c in restricted_rows)

            records: list[dict[str, object]] = []

            # Authoritative latest resolution timestamp per grievance (single aggregated subquery; zero N+1)
            latest_resolution_sq = (
                select(
                    GrievanceResolution.grievance_id.label("grievance_id"),
                    func.max(GrievanceResolution.resolved_at).label("latest_resolved_at"),
                )
                .group_by(GrievanceResolution.grievance_id)
                .subquery()
            )

            # Operational grievances (strictly non-sensitive + current category master safe)
            op_stmt = (
                select(Grievance, GrievanceCategory, latest_resolution_sq.c.latest_resolved_at)
                .join(GrievanceCategory, Grievance.category_id == GrievanceCategory.category_id)
                .outerjoin(
                    latest_resolution_sq,
                    Grievance.id == latest_resolution_sq.c.grievance_id,
                )
                .where(
                    Grievance.is_sensitive.is_(False),
                    Grievance.identity_hiding.is_(False),
                    GrievanceCategory.sensitive.is_(False),
                    GrievanceCategory.identity_hiding.is_(False),
                )
            )
            if allowed_depts is not None:
                op_stmt = op_stmt.where(Grievance.department_id.in_(allowed_depts))
            if clean_cat is not None:
                op_stmt = op_stmt.where(Grievance.category_id == clean_cat)
            if clean_taluka_norm is not None:
                op_stmt = op_stmt.where(
                    func.lower(func.trim(Grievance.taluka_name)) == clean_taluka_norm
                )
            op_stmt = op_stmt.order_by(
                Grievance.submitted_at.desc(), Grievance.id.asc()
            ).limit(bounded_limit)

            # Load known canonical localities from historical archive for text fallback
            hist_loc_rows = (
                self._session.execute(
                    select(HistoricalGrievance.broad_location_locality)
                    .where(HistoricalGrievance.broad_location_locality.is_not(None))
                    .distinct()
                )
                .scalars()
                .all()
            )
            known_localities = tuple(
                sorted(
                    {
                        *(str(loc).strip() for loc in hist_loc_rows if str(loc).strip()),
                        *_EXTRA_NANDED_LOCALITIES,
                    },
                    key=len,
                    reverse=True,
                )
            )

            for grv, cat, latest_resolved_at in self._session.execute(op_stmt).all():
                resolved_locality = _infer_locality_from_text(
                    grv.location_description,
                    grv.title,
                    grv.description,
                    known_localities,
                )
                records.append(
                    {
                        "id": str(grv.id),
                        "grievance_id": grv.tracking_number,
                        "category_id": grv.category_id,
                        "department_id": grv.department_id,
                        "taluka_name": grv.taluka_name,
                        "location_description": resolved_locality,
                        "submitted_at": grv.submitted_at,
                        "status": grv.status,
                        "resolved_at": (
                            latest_resolved_at
                            if grv.status in {"RESOLVED", "CLOSED"}
                            else None
                        ),
                        "is_sensitive": bool(grv.is_sensitive),
                        "identity_hiding": bool(grv.identity_hiding),
                        "current_category_sensitive": bool(cat.sensitive),
                        "current_category_identity_hiding": bool(cat.identity_hiding),
                        "citizen_id": str(grv.citizen_id),
                        "idempotency_key": (
                            str(grv.idempotency_key)
                            if grv.idempotency_key is not None
                            else None
                        ),
                    }
                )

            if include_history:
                hist_stmt = (
                    select(HistoricalGrievance, GrievanceCategory)
                    .join(
                        GrievanceCategory,
                        HistoricalGrievance.category_id == GrievanceCategory.category_id,
                    )
                    .where(
                        HistoricalGrievance.sensitive.is_(False),
                        HistoricalGrievance.identity_hiding.is_(False),
                        GrievanceCategory.sensitive.is_(False),
                        GrievanceCategory.identity_hiding.is_(False),
                    )
                )
                if allowed_depts is not None:
                    hist_stmt = hist_stmt.where(
                        HistoricalGrievance.department_id.in_(allowed_depts)
                    )
                if clean_cat is not None:
                    hist_stmt = hist_stmt.where(HistoricalGrievance.category_id == clean_cat)
                if clean_taluka_norm is not None:
                    hist_stmt = hist_stmt.where(
                        func.lower(func.trim(HistoricalGrievance.broad_location_taluka))
                        == clean_taluka_norm
                    )
                hist_stmt = hist_stmt.order_by(
                    HistoricalGrievance.submission_date.desc(),
                    HistoricalGrievance.grievance_id.asc(),
                ).limit(bounded_limit)

                for hist, cat in self._session.execute(hist_stmt).all():
                    records.append(
                        {
                            "grievance_id": hist.grievance_id,
                            "category_id": hist.category_id,
                            "department_id": hist.department_id,
                            "broad_location_taluka": hist.broad_location_taluka,
                            "broad_location_locality": hist.broad_location_locality,
                            "submission_date": hist.submission_date,
                            "resolution_date": hist.resolution_date,
                            "status": hist.status,
                            "sensitive": bool(hist.sensitive),
                            "identity_hiding": bool(hist.identity_hiding),
                            "current_category_sensitive": bool(cat.sensitive),
                            "current_category_identity_hiding": bool(cat.identity_hiding),
                        }
                    )

            create_scoped = getattr(self._policy, "create_request_scoped_resolver", None)
            request_policy = (
                create_scoped() if callable(create_scoped) else self._policy
            )

            result: HotspotAnalysisResult = analyze_recurring_hotspots(
                records,
                episode_window_days=episode_window_days,
                recurrence_gap_days=recurrence_gap_days,
                min_hotspot_episodes=min_hotspot_episodes,
                allowed_departments=allowed_depts,
                allowed_talukas=frozenset({clean_taluka}) if clean_taluka else None,
                include_sensitive=False,
                caller=current_user,
                policy_resolver=request_policy,
                restricted_categories=restricted_cats,
            )
            return _to_response(result)
        except (AuthorizationError, ServiceValidationError):
            raise
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from None
        except SQLAlchemyError:
            raise GrievanceUnavailableError(
                "Hotspot analytics service is temporarily unavailable."
            ) from None


def _to_response(result: HotspotAnalysisResult) -> HotspotAnalysisResponse:
    return HotspotAnalysisResponse(
        classification=result.classification,  # type: ignore[arg-type]
        episodes=tuple(
            IncidentEpisodeSchema(
                episode_id=e.episode_id,
                taluka=e.taluka,
                locality=e.locality,
                issue_family=e.issue_family,
                start_date=e.start_date,
                end_date=e.end_date,
                report_count=e.report_count,
                grievance_ids=e.grievance_ids,
                category_ids=e.category_ids,
                was_repaired=e.was_repaired,
                repaired_at=e.repaired_at,
            )
            for e in result.episodes
        ),
        hotspot_localities=result.hotspot_localities,
        cross_category_links=tuple(
            CrossCategoryLinkSchema(
                taluka=c.taluka,
                locality=c.locality,
                category_ids=c.category_ids,
                issue_family=c.issue_family,
                explanation=c.explanation,
                supporting_grievance_ids=c.supporting_grievance_ids,
            )
            for c in result.cross_category_links
        ),
        possible_root_causes=tuple(
            RootCauseHypothesisSchema(
                hypothesis=h.hypothesis,
                supporting_grievance_ids=h.supporting_grievance_ids,
                cross_category_supported=h.cross_category_supported,
                confidence_level=h.confidence_level,  # type: ignore[arg-type]
                uncertainty_note=h.uncertainty_note,
            )
            for h in result.possible_root_causes
        ),
        uncertainty_explanation=result.uncertainty_explanation,
        preventive_inspections=tuple(
            PreventiveInspectionSchema(
                taluka=p.taluka,
                locality=p.locality,
                recommended_departments=p.recommended_departments,
                inspection_scope=p.inspection_scope,
                rationale=p.rationale,
                requires_officer_review=p.requires_officer_review,
                auto_dispatched=p.auto_dispatched,
            )
            for p in result.preventive_inspections
        ),
        supporting_references=tuple(
            GrievanceReferenceSchema(
                grievance_id=r.grievance_id,
                category_id=r.category_id,
                department_id=r.department_id,
                taluka=r.taluka,
                locality=r.locality,
                submitted_at=r.submitted_at,
                status=r.status,
                resolved_at=r.resolved_at,
            )
            for r in result.supporting_references
        ),
        excluded_retry_ids=result.excluded_retry_ids,
        privacy_excluded_count=result.privacy_excluded_count,
        requires_human_review=result.requires_human_review,
    )
