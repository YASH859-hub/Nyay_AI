from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
)

from ..core.exceptions import DatabaseConfigurationError
from ..core.config import get_settings
from ..services.exceptions import (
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


def _cors_headers(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin")
    if origin and origin in get_settings().cors_allowed_origins:
        return {"Access-Control-Allow-Origin": origin}
    return {}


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
        headers=_cors_headers(request),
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
        headers=_cors_headers(request),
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
        headers=_cors_headers(request),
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
            headers=_cors_headers(request),
        )
    return JSONResponse(
        status_code=500,
        content=_envelope(
            "DATA_INTEGRITY_ERROR",
            "A required reference-data value is inconsistent.",
        ),
        headers=_cors_headers(request),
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
        headers=_cors_headers(request),
    )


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
        headers=_cors_headers(request),
    )
