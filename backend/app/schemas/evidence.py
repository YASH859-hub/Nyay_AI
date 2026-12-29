"""Pydantic schemas and privacy-safe projections for Phase 6.3 grievance evidence."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from ..intelligence.evidence.assessment import (
    EvidenceImage,
    LinkedEvidenceAssessment,
    assess_linked_evidence_pair,
)


class EvidenceType(StrEnum):
    CITIZEN_INITIAL = "CITIZEN_INITIAL"
    CITIZEN_ADDITIONAL = "CITIZEN_ADDITIONAL"
    OFFICER_RESOLUTION = "OFFICER_RESOLUTION"
    CITIZEN_DISPUTE = "CITIZEN_DISPUTE"
    CITIZEN_REOPEN = "CITIZEN_REOPEN"


class AttachmentUploadStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    LINKED = "LINKED"
    FAILED = "FAILED"
    DELETE_PENDING = "DELETE_PENDING"
    DELETED = "DELETED"
    EXPIRED = "EXPIRED"


class EvidenceVariant(StrEnum):
    THUMBNAIL = "thumbnail"
    FULL = "full"


class EvidenceAuditEventType(StrEnum):
    UPLOAD_RESERVED = "UPLOAD_RESERVED"
    UPLOAD_COMPLETED = "UPLOAD_COMPLETED"
    UPLOAD_FAILED = "UPLOAD_FAILED"
    EVIDENCE_LINKED = "EVIDENCE_LINKED"
    EVIDENCE_DELETED = "EVIDENCE_DELETED"
    ACCESS_AUTHORIZED = "ACCESS_AUTHORIZED"
    ACCESS_DENIED = "ACCESS_DENIED"
    SIGNED_ACCESS_ISSUED = "SIGNED_ACCESS_ISSUED"
    CLEANUP_COMPLETED = "CLEANUP_COMPLETED"


class AttachmentResponse(BaseModel):
    """Privacy-safe attachment projection excluding private keys, buckets, and uploader identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    grievance_id: UUID
    evidence_type: EvidenceType
    upload_status: AttachmentUploadStatus
    mime_type: str
    file_size_bytes: int = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    thumbnail_available: bool
    caption: str | None = Field(default=None, repr=False)
    assignment_id: UUID | None = None
    resolution_id: UUID | None = None
    feedback_id: UUID | None = None
    reopening_id: UUID | None = None
    content_sha256: str
    created_at: datetime
    finalized_at: datetime | None = None
    version: int = Field(ge=1)
    restricted_by_privacy: bool = False
    access_allowed: bool = True


class AttachmentListResponse(BaseModel):
    """Paginated evidence listing response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[AttachmentResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total: int = Field(ge=0)
    has_more: bool


class EvidenceAccessResponse(BaseModel):
    """Short-lived signed access response with strict repr redaction."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    variant: EvidenceVariant
    access_url: str = Field(repr=False)
    expires_in_seconds: int = Field(gt=0)

    def __repr__(self) -> str:
        return (
            f"EvidenceAccessResponse(attachment_id={self.attachment_id!r}, "
            f"variant={self.variant!r}, expires_in_seconds={self.expires_in_seconds!r})"
        )

    __str__ = __repr__


class AttachmentDeleteResponse(BaseModel):
    """Authorized soft-deletion confirmation response."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    grievance_id: UUID
    upload_status: AttachmentUploadStatus
    deleted_at: datetime


class EvidenceComparisonCycleResponse(BaseModel):
    """Resolution cycle grouping resolution, dispute, and reopening photographs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    resolution_id: UUID
    resolution_cycle: int = Field(ge=1)
    resolved_at: datetime
    resolution_evidence: list[AttachmentResponse]
    dispute_evidence: list[AttachmentResponse]
    reopening_evidence: list[AttachmentResponse]


class EvidenceComparisonResponse(BaseModel):
    """Authorized before-and-after evidence timeline across original and resolution cycles."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    original_evidence: list[AttachmentResponse]
    additional_evidence: list[AttachmentResponse]
    resolution_cycles: list[EvidenceComparisonCycleResponse]

class EvidenceAssessmentPairResponse(BaseModel):
    """Staff-only assessment signals for one before/after photo pair."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    before_attachment_id: UUID
    after_attachment_id: UUID
    assessment: Literal["HUMAN_REVIEW_REQUIRED", "INCONCLUSIVE"]
    possible_reuse: bool
    location_consistency: Literal["MATCH", "MISMATCH", "UNKNOWN"]
    timestamp_consistency: Literal["MATCH", "MISMATCH", "UNKNOWN"]
    quality_observations: list[str]
    observations: list[str]
    repair_proven: bool
    officer_note: str | None = Field(default=None, repr=False)


class EvidenceAssessmentResponse(BaseModel):
    """Staff-only evidence assessment results grouped for a grievance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: UUID
    pairs: list[EvidenceAssessmentPairResponse]


class AiEvidenceItem(BaseModel):
    """Controlled internal projection for future vision analysis pipelines (no PII/URLs)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attachment_id: UUID
    grievance_id: UUID
    evidence_type: EvidenceType
    storage_bucket: str
    storage_object_key: str
    thumbnail_object_key: str
    mime_type: str
    content_sha256: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    resolution_id: UUID | None = None
    created_at: datetime
