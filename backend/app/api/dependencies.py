from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Annotated

from fastapi import Depends, Path, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..core.exceptions import DatabaseConfigurationError
from ..database.session import get_db, get_session_factory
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


def get_writable_db():
    """Yield a request-scoped writable session; rolls back on error and closes."""
    session = get_session_factory()()
    try:
        connection = session.connection()
        read_only = connection.execute(
            text("SHOW transaction_read_only")
        ).scalar_one()
        if read_only == "on":
            raise DatabaseConfigurationError(
                "The writable database transaction is read-only."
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
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> PaginationParams:
    for name in ("page", "page_size"):
        if len(request.query_params.getlist(name)) > 1:
            raise ServiceValidationError(
                f"{name} must not be repeated."
            )
        value = request.query_params.get(name)
        if value is not None and (
            not value
            or value.strip() != value
            or not value.isascii()
            or not value.isdigit()
        ):
            raise ServiceValidationError(
                f"{name} must be a positive integer."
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


def validate_category_department_filter(
    department_id: str | None = Query(default=None, min_length=1, max_length=100),
) -> str | None:
    if department_id is None:
        return None
    normalized = department_id.strip()
    if not normalized:
        raise ServiceValidationError("department_id must not be blank.")
    return normalized


def validate_department_taluka_filter(
    taluka_name: str | None = Query(default=None, min_length=1, max_length=200),
) -> str | None:
    if taluka_name is None:
        return None
    normalized = taluka_name.strip()
    if not normalized:
        raise ServiceValidationError("taluka_name must not be blank.")
    return normalized


def validate_taluka_name(
    name: str = Query(min_length=1, max_length=200),
) -> str:
    normalized = name.strip()
    if not normalized:
        raise ServiceValidationError("name must not be blank.")
    return normalized


def validate_category_id(category_id: str = Path(min_length=1, max_length=100)) -> str:
    normalized = category_id.strip()
    if not normalized or any(char.isspace() for char in normalized):
        raise ServiceValidationError("category_id is invalid.")
    return normalized


def validate_department_id(department_id: str = Path(min_length=1, max_length=100)) -> str:
    normalized = department_id.strip()
    if not normalized or any(char.isspace() for char in normalized):
        raise ServiceValidationError("department_id is invalid.")
    return normalized


def reject_detail_query(request: Request) -> None:
    if request.query_params:
        raise ServiceValidationError(
            "Unsupported query parameters are not allowed."
        )


def validate_category_list_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size", "department_id"})


def validate_department_list_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size", "taluka_name"})


def validate_department_categories_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size"})


def validate_taluka_list_query(request: Request) -> None:
    validate_reference_query(request, {"page", "page_size"})


def validate_taluka_validation_query(request: Request) -> None:
    validate_reference_query(request, {"name"})


def get_reference_session_opener(
    request: Request,
) -> Callable[[], AbstractContextManager[Session]]:
    factory: Callable[[], Iterator[Session]] = request.app.dependency_overrides.get(
        get_reference_db,
        get_reference_db,
    )

    @contextmanager
    def _open_session() -> Iterator[Session]:
        generator = factory()
        session = next(generator)
        try:
            yield session
        except BaseException as exc:
            try:
                generator.throw(exc)
            except StopIteration:
                pass
            raise
        else:
            try:
                next(generator)
            except StopIteration:
                pass

    return _open_session


def get_writable_session_opener(
    request: Request,
) -> Callable[[], AbstractContextManager[Session]]:
    factory: Callable[[], Iterator[Session]] = request.app.dependency_overrides.get(
        get_writable_db,
        get_writable_db,
    )

    @contextmanager
    def _open_session() -> Iterator[Session]:
        generator = factory()
        session = next(generator)
        try:
            yield session
        except BaseException as exc:
            try:
                generator.throw(exc)
            except StopIteration:
                pass
            raise
        else:
            try:
                next(generator)
            except StopIteration:
                pass

    return _open_session


def set_private_cache_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Authorization"


__all__ = [
    "get_db",
    "get_reference_db",
    "get_reference_session_opener",
    "get_writable_db",
    "get_writable_session_opener",
    "set_private_cache_headers",
    "get_category_repository",
    "get_department_repository",
    "get_taluka_repository",
    "get_category_service",
    "get_department_service",
    "get_taluka_service",
]
