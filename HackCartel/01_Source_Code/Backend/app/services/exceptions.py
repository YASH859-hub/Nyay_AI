class ServiceError(Exception):
    """Base domain error for application services."""


class ServiceValidationError(ServiceError, ValueError):
    """A service request or repository result is invalid."""


class ResourceNotFoundError(ServiceError):
    """A required authoritative resource was not found."""


class ServiceDataIntegrityError(ServiceError):
    """Required repository data is inconsistent or incomplete."""


class ServiceUnavailableError(ServiceError):
    """A repository or database operation is unavailable."""


class GrievanceApplicationError(ServiceError):
    """Controlled API-level grievance error with explicit code, status, and safe fields."""

    status_code: int = 400
    error_code: str = "GRIEVANCE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        fields: tuple[dict[str, str], ...] | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.message = message
        self.fields = fields


class BadRequestError(GrievanceApplicationError):
    status_code = 400
    error_code = "BAD_REQUEST"


class ProfileIncompleteError(GrievanceApplicationError):
    status_code = 409
    error_code = "PROFILE_INCOMPLETE"


class IdempotencyConflictError(GrievanceApplicationError):
    status_code = 409
    error_code = "IDEMPOTENCY_CONFLICT"


class InvalidCategoryError(GrievanceApplicationError):
    status_code = 422
    error_code = "INVALID_CATEGORY"


class InvalidTalukaError(GrievanceApplicationError):
    status_code = 422
    error_code = "INVALID_TALUKA"


class DepartmentUnavailableError(GrievanceApplicationError):
    status_code = 422
    error_code = "DEPARTMENT_UNAVAILABLE"


class GrievanceNotFoundError(ResourceNotFoundError):
    """Requested grievance was not found or is outside the caller's scope (HTTP 404)."""


class GrievanceUnavailableError(ServiceUnavailableError):
    """Operational grievance persistence or database dependency is unavailable (HTTP 503)."""


class GrievanceVersionConflictError(GrievanceApplicationError):
    status_code = 409
    error_code = "GRIEVANCE_VERSION_CONFLICT"


class InvalidStatusTransitionError(GrievanceApplicationError):
    status_code = 409
    error_code = "INVALID_STATUS_TRANSITION"


class OfficerNotEligibleError(GrievanceApplicationError):
    status_code = 409
    error_code = "OFFICER_NOT_ELIGIBLE"


class AssignmentRequiredError(GrievanceApplicationError):
    status_code = 409
    error_code = "ASSIGNMENT_REQUIRED"


class AssignmentConflictError(GrievanceApplicationError):
    status_code = 409
    error_code = "ASSIGNMENT_CONFLICT"


class ResolutionAlreadyExistsError(GrievanceApplicationError):
    status_code = 409
    error_code = "RESOLUTION_ALREADY_EXISTS"


class WorkflowActionForbiddenError(GrievanceApplicationError):
    status_code = 403
    error_code = "WORKFLOW_ACTION_FORBIDDEN"


class SensitiveWorkflowRestrictedError(GrievanceApplicationError):
    status_code = 403
    error_code = "SENSITIVE_WORKFLOW_RESTRICTED"


class LocationServiceError(ServiceError):
    """Controlled, sanitized API error for Phase 6.6 location resolution."""

    status_code: int = 503
    error_code: str = "LOCATION_SERVICE_UNAVAILABLE"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        self.message = message
        self.retry_after_seconds = retry_after_seconds


class LocationServiceDisabledError(LocationServiceError):
    status_code = 503
    error_code = "LOCATION_SERVICE_DISABLED"


class LocationServiceUnavailableError(LocationServiceError):
    status_code = 503
    error_code = "LOCATION_SERVICE_UNAVAILABLE"


class LocationRateLimitError(LocationServiceError):
    status_code = 429
    error_code = "LOCATION_RATE_LIMITED"



class EvidenceFeatureDisabledError(GrievanceApplicationError):
    status_code = 503
    error_code = "EVIDENCE_FEATURE_DISABLED"


class EvidenceStorageUnavailableError(GrievanceApplicationError):
    status_code = 503
    error_code = "EVIDENCE_STORAGE_UNAVAILABLE"


class EvidenceNotFoundError(GrievanceApplicationError):
    status_code = 404
    error_code = "ATTACHMENT_NOT_FOUND"


class EvidenceForbiddenError(GrievanceApplicationError):
    status_code = 403
    error_code = "EVIDENCE_ACTION_FORBIDDEN"


class SensitiveEvidenceRestrictedError(GrievanceApplicationError):
    status_code = 403
    error_code = "SENSITIVE_EVIDENCE_RESTRICTED"


class EvidenceQuotaExceededError(GrievanceApplicationError):
    status_code = 409
    error_code = "EVIDENCE_QUOTA_EXCEEDED"


class DuplicateEvidenceError(GrievanceApplicationError):
    status_code = 409
    error_code = "DUPLICATE_EVIDENCE"


class InvalidEvidenceAssociationError(GrievanceApplicationError):
    status_code = 422
    error_code = "INVALID_EVIDENCE_ASSOCIATION"


class ResolutionNotAvailableError(GrievanceApplicationError):
    status_code = 409
    error_code = "RESOLUTION_NOT_AVAILABLE"


class ResolutionMismatchError(GrievanceApplicationError):
    status_code = 409
    error_code = "RESOLUTION_MISMATCH"


class DuplicateDecisionError(GrievanceApplicationError):
    status_code = 409
    error_code = "DUPLICATE_DECISION"


class GrievanceAlreadyReopenedError(GrievanceApplicationError):
    status_code = 409
    error_code = "GRIEVANCE_ALREADY_REOPENED"


class PolicyConflictError(GrievanceApplicationError):
    status_code = 409
    error_code = "POLICY_CONFLICT"


class PolicyValidationError(GrievanceApplicationError):
    status_code = 422
    error_code = "POLICY_VALIDATION_FAILED"
