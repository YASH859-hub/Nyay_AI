from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
)

from ..core.exceptions import (
    AuthConfigurationError,
    AuthInfrastructureError,
    AuthenticationError,
    AuthorizationError,
    DatabaseConfigurationError,
)
from ..core.config import get_settings
from ..services.exceptions import (
    GrievanceApplicationError,
    GrievanceNotFoundError,
    GrievanceUnavailableError,
    LocationServiceError,
    ResourceNotFoundError,
    ServiceDataIntegrityError,
    ServiceUnavailableError,
    ServiceValidationError,
)


def _envelope(code: str, message: str, fields=None) -> dict:
    error = {"code": code, "message": message}
    if fields is not None:
        error["fields"] = fields
    return {"error": error}


def _cors_headers(
    request: Request,
    *,
    expose_retry_after: bool = False,
) -> dict[str, str]:
    origin = request.headers.get("origin")
    if origin and origin in get_settings().cors_allowed_origins:
        headers = {
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
        }
        if expose_retry_after:
            headers["Access-Control-Expose-Headers"] = "Retry-After"
        return headers
    return {}


def _merge_vary(existing: str | None, *values: str) -> str:
    parts: list[str] = []
    if existing:
        for item in existing.split(","):
            cleaned = item.strip()
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
    for val in values:
        if val and val not in parts:
            parts.append(val)
    return ", ".join(parts)


def _error_headers(
    request: Request,
    *,
    extra: dict[str, str] | None = None,
    expose_retry_after: bool = False,
) -> dict[str, str]:
    headers = _cors_headers(request, expose_retry_after=expose_retry_after)
    if extra:
        headers.update(extra)
    if request.url.path.startswith("/api/v1/location"):
        headers["Cache-Control"] = "no-store, private"
        headers["Pragma"] = "no-cache"
        headers["Vary"] = _merge_vary(headers.get("Vary"), "Authorization")
    return headers


async def service_validation_handler(
    request: Request,
    exc: ServiceValidationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=_envelope(
            "VALIDATION_ERROR",
            "The request contains invalid parameters.",
        ),
        headers=_error_headers(request),
    )


async def resource_not_found_handler(
    request: Request,
    exc: ResourceNotFoundError,
) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content=_envelope(
            "RESOURCE_NOT_FOUND",
            "The requested resource was not found.",
        ),
        headers=_cors_headers(request),
    )


async def service_integrity_handler(
    request: Request,
    exc: ServiceDataIntegrityError,
) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content=_envelope(
            "DATA_INTEGRITY_ERROR",
            "A required reference-data value is inconsistent.",
        ),
        headers=_cors_headers(request),
    )


async def service_unavailable_handler(
    request: Request,
    exc: ServiceUnavailableError,
) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=_envelope(
            "SERVICE_UNAVAILABLE",
            "The reference service is unavailable.",
        ),
        headers=_error_headers(request),
    )


async def database_configuration_handler(
    request: Request,
    exc: DatabaseConfigurationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=_envelope(
            "SERVICE_UNAVAILABLE",
            "The database service is unavailable.",
        ),
        headers=_error_headers(request),
    )


async def sqlalchemy_handler(
    request: Request,
    exc: SQLAlchemyError,
) -> JSONResponse:
    if isinstance(exc, (OperationalError, InterfaceError, DBAPIError)):
        return JSONResponse(
            status_code=503,
            content=_envelope(
                "SERVICE_UNAVAILABLE",
                "The database service is unavailable.",
            ),
            headers=_error_headers(request),
        )
    return JSONResponse(
        status_code=500,
        content=_envelope(
            "DATA_INTEGRITY_ERROR",
            "A required reference-data value is inconsistent.",
        ),
        headers=_error_headers(request),
    )


async def request_validation_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    fields = []
    for error in exc.errors():
        location = error.get("loc", ())
        field = str(location[-1]) if location else "request"
        allowed_fields = {
            "page",
            "page_size",
            "department_id",
            "taluka_name",
            "name",
            "category_id",
            "display_name",
            "preferred_language",
            "title",
            "description",
            "original_language",
            "location_description",
            "status",
            "priority",
            "overdue",
            "submitted_from",
            "submitted_to",
            "tracking_number",
            "grievance_id",
            "idempotency_key",
            "officer_membership_id",
            "expected_version",
            "assignment_reason",
            "reason",
            "public_resolution_summary",
            "internal_resolution_notes",
            "due_within_24_hours",
            "file",
            "caption",
            "variant",
            "evidence_type",
            "resolution_attachment_ids",
            "dispute_attachment_ids",
            "reopen_attachment_ids",
            "latitude",
            "longitude",
            "accuracy_meters",
            "locale",
            "purpose",
            "suggested_device_taluka",
            "department_role",
            "is_active",
            "search",
            "role",
            "sla_state",
            "escalated",
            "human_review_required",
            "assigned_officer_id",
            "action",
            "target_entity_type",
            "date_from",
            "date_to",
        }
        if field not in allowed_fields:
            field = "request"
        fields.append({
            "field": field,
            "message": "Invalid or out-of-range parameter.",
        })
    return JSONResponse(
        status_code=422,
        content=_envelope(
            "VALIDATION_ERROR",
            "The request contains invalid parameters.",
            fields or None,
        ),
        headers=_error_headers(request),
    )


async def authentication_error_handler(
    request: Request,
    exc: AuthenticationError,
) -> JSONResponse:
    del exc
    return JSONResponse(
        status_code=401,
        content=_envelope(
            "AUTHENTICATION_REQUIRED",
            "Authentication credentials are missing, invalid, or expired.",
        ),
        headers=_error_headers(request, extra={"WWW-Authenticate": "Bearer"}),
    )


async def authorization_error_handler(
    request: Request,
    exc: AuthorizationError,
) -> JSONResponse:
    del exc
    return JSONResponse(
        status_code=403,
        content=_envelope(
            "AUTHORIZATION_DENIED",
            "Access denied for the requested resource.",
        ),
        headers=_error_headers(request),
    )


async def auth_infrastructure_handler(
    request: Request,
    exc: AuthInfrastructureError | AuthConfigurationError,
) -> JSONResponse:
    del exc
    return JSONResponse(
        status_code=503,
        content=_envelope(
            "AUTH_SERVICE_UNAVAILABLE",
            "The authentication service is temporarily unavailable.",
        ),
        headers=_error_headers(request),
    )


async def grievance_application_error_handler(
    request: Request,
    exc: GrievanceApplicationError,
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=_envelope(
            exc.error_code,
            exc.message,
            exc.fields,
        ),
        headers=_cors_headers(request),
    )


async def grievance_not_found_handler(
    request: Request,
    exc: GrievanceNotFoundError,
) -> JSONResponse:
    del exc
    return JSONResponse(
        status_code=404,
        content=_envelope(
            "GRIEVANCE_NOT_FOUND",
            "The requested grievance was not found.",
        ),
        headers=_cors_headers(request),
    )


async def grievance_unavailable_handler(
    request: Request,
    exc: GrievanceUnavailableError,
) -> JSONResponse:
    del exc
    return JSONResponse(
        status_code=503,
        content=_envelope(
            "GRIEVANCE_SUBMISSION_UNAVAILABLE",
            "The grievance service is temporarily unavailable.",
        ),
        headers=_cors_headers(request),
    )


async def location_service_error_handler(
    request: Request,
    exc: LocationServiceError,
) -> JSONResponse:
    has_retry_after = exc.retry_after_seconds is not None and exc.retry_after_seconds > 0
    extra: dict[str, str] = {}
    if has_retry_after:
        extra["Retry-After"] = str(int(exc.retry_after_seconds))
    headers = _error_headers(
        request,
        extra=extra,
        expose_retry_after=has_retry_after,
    )
    headers["Cache-Control"] = "no-store, private"
    headers["Pragma"] = "no-cache"
    headers["Vary"] = _merge_vary(headers.get("Vary"), "Authorization")
    return JSONResponse(
        status_code=exc.status_code,
        content=_envelope(
            exc.error_code,
            exc.message,
        ),
        headers=headers,
    )


def register_auth_exception_handlers(app) -> None:
    app.add_exception_handler(LocationServiceError, location_service_error_handler)
    app.add_exception_handler(GrievanceApplicationError, grievance_application_error_handler)
    app.add_exception_handler(GrievanceNotFoundError, grievance_not_found_handler)
    app.add_exception_handler(GrievanceUnavailableError, grievance_unavailable_handler)
    app.add_exception_handler(AuthConfigurationError, auth_infrastructure_handler)
    app.add_exception_handler(AuthInfrastructureError, auth_infrastructure_handler)
    app.add_exception_handler(AuthenticationError, authentication_error_handler)
    app.add_exception_handler(AuthorizationError, authorization_error_handler)


async def unexpected_error_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content=_envelope(
            "INTERNAL_SERVER_ERROR",
            "An internal server error occurred.",
        ),
        headers=_error_headers(request),
    )
