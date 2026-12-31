import pytest

from backend.app.repositories import RepositoryDatabaseError, RepositoryValidationError
from backend.app.services.exceptions import (
    ServiceUnavailableError,
    ServiceValidationError,
)
from backend.app.services.category import CategoryService


class ValidationRepository:
    def get_by_id(self, category_id):
        raise RepositoryValidationError("bad category")


class DatabaseRepository:
    def get_by_id(self, category_id):
        raise RepositoryDatabaseError("connection details")


def test_repository_validation_is_translated():
    service = CategoryService(ValidationRepository(), object())
    with pytest.raises(ServiceValidationError) as exc:
        service.get_category("C1")
    assert "CANARY" not in str(exc.value)


def test_repository_database_error_is_safe():
    service = CategoryService(DatabaseRepository(), object())
    with pytest.raises(ServiceUnavailableError) as exc:
        service.get_category("C1")
    assert "connection" not in str(exc.value)


def test_category_routing_repository_database_error_is_translated():
    class RoutingRepository:
        def get_with_department(self, category_id):
            raise RepositoryDatabaseError("CANARY_PASSWORD")

    service = CategoryService(RoutingRepository(), object())
    with pytest.raises(ServiceUnavailableError) as exc:
        service.get_routing_context("C1")
    assert "CANARY" not in str(exc.value)
