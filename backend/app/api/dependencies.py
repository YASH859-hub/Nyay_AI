from typing import Annotated

from fastapi import Depends, Query, Request
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..core.exceptions import DatabaseConfigurationError
from ..database.session import get_session_factory
from ..repositories import (
    CategoryRepository,
    DepartmentRepository,
    TalukaRepository,
)
from ..services import (
    CategoryService,
    DepartmentService,
    TalukaService,
)
from ..schemas.common import PaginationParams
from ..services.exceptions import ServiceValidationError


def get_db():
    session = get_session_factory()()
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def get_reference_db():
    """Yield a request-scoped session in an explicit read-only transaction."""
    session = get_session_factory()()
    try:
        connection = session.connection()
        connection.execute(text("SET TRANSACTION READ ONLY"))
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one()
        if read_only != "on":
            raise DatabaseConfigurationError(
                "The database transaction could not be set read-only."
            )
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def get_category_repository(
    session: Annotated[Session, Depends(get_reference_db)],
) -> CategoryRepository:
    return CategoryRepository(session)


def get_department_repository(
    session: Annotated[Session, Depends(get_reference_db)],
) -> DepartmentRepository:
    return DepartmentRepository(session)


def get_taluka_repository(
    session: Annotated[Session, Depends(get_reference_db)],
) -> TalukaRepository:
    return TalukaRepository(session)


def get_category_service(
    category_repository: Annotated[
        CategoryRepository,
        Depends(get_category_repository),
    ],
    department_repository: Annotated[
        DepartmentRepository,
        Depends(get_department_repository),
    ],
) -> CategoryService:
    return CategoryService(category_repository, department_repository)


def get_taluka_service(
    taluka_repository: Annotated[TalukaRepository, Depends(get_taluka_repository)],
) -> TalukaService:
    return TalukaService(taluka_repository)


def get_department_service(
    department_repository: Annotated[
        DepartmentRepository,
        Depends(get_department_repository),
    ],
    taluka_service: Annotated[TalukaService, Depends(get_taluka_service)],
) -> DepartmentService:
    return DepartmentService(department_repository, taluka_service)


def get_pagination(
    request: Request,
    page: str = Query(default="1"),
    page_size: str = Query(default="20"),
) -> PaginationParams:
    for name in ("page", "page_size"):
        if len(request.query_params.getlist(name)) > 1:
            raise ServiceValidationError(
                f"{name} must not be repeated."
            )
    try:
        return PaginationParams(page=page, page_size=page_size)
    except ValidationError:
        raise ServiceValidationError(
            "Pagination parameters are invalid."
        ) from None


def validate_reference_query(
    request: Request,
    allowed: set[str],
) -> None:
    for name in request.query_params:
        if name not in allowed:
            raise ServiceValidationError(
                "An unsupported query parameter was supplied."
            )
    for name in allowed:
        if len(request.query_params.getlist(name)) > 1:
            raise ServiceValidationError(
                f"{name} must not be repeated."
            )


__all__ = [
    "get_db",
    "get_reference_db",
    "get_category_repository",
    "get_department_repository",
    "get_taluka_repository",
    "get_category_service",
    "get_department_service",
    "get_taluka_service",
]
