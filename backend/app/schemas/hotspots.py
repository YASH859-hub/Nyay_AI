"""Pydantic v2 API schemas for Extension 06 recurring hotspot analytics."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


HotspotClassificationLiteral = Literal[
    "SINGLE_INCIDENT_MULTIPLE_REPORTS",
    "RECURRING_HOTSPOT",
    "SEPARATE_INCIDENTS",
    "INSUFFICIENT_DATA",
]


class GrievanceReferenceSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str
    category_id: str
    department_id: str
    taluka: str
    locality: str
    submitted_at: str | None
    status: str
    resolved_at: str | None


class IncidentEpisodeSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: str
    taluka: str
    locality: str
    issue_family: str
    start_date: str | None
    end_date: str | None
    report_count: int
    grievance_ids: tuple[str, ...]
    category_ids: tuple[str, ...]
    was_repaired: bool
    repaired_at: str | None


class CrossCategoryLinkSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    taluka: str
    locality: str
    category_ids: tuple[str, ...]
    issue_family: str
    explanation: str
    supporting_grievance_ids: tuple[str, ...]


class RootCauseHypothesisSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    hypothesis: str
    supporting_grievance_ids: tuple[str, ...]
    cross_category_supported: bool
    confidence_level: Literal["LOW", "MODERATE"]
    uncertainty_note: str


class PreventiveInspectionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    taluka: str
    locality: str
    recommended_departments: tuple[str, ...]
    inspection_scope: str
    rationale: str
    requires_officer_review: bool = True
    auto_dispatched: bool = False


class HotspotAnalysisResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    classification: HotspotClassificationLiteral
    episodes: tuple[IncidentEpisodeSchema, ...]
    hotspot_localities: tuple[str, ...]
    cross_category_links: tuple[CrossCategoryLinkSchema, ...]
    possible_root_causes: tuple[RootCauseHypothesisSchema, ...]
    uncertainty_explanation: str
    preventive_inspections: tuple[PreventiveInspectionSchema, ...]
    supporting_references: tuple[GrievanceReferenceSchema, ...]
    excluded_retry_ids: tuple[str, ...]
    privacy_excluded_count: int
    requires_human_review: bool = True
