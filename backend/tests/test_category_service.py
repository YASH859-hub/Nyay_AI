import pytest

from backend.app.services.category import CategoryService
from backend.tests.service_fakes import FakeCategory, FakeCategoryRepository


def test_category_lookup_and_policy_context():
    category = FakeCategory()
    service = CategoryService(
        FakeCategoryRepository(category),
        FakeCategoryRepository(category),
    )
    detail = service.get_category(" C1 ")
    assert detail.category_id == "C1"
    policy = service.get_policy_context("C1")
    assert policy.is_auto_resolution_candidate is True
    assert policy.sensitive is False
    assert policy.identity_hiding is False


def test_sensitive_category_is_never_candidate():
    category = FakeCategory(sensitive=True)
    service = CategoryService(FakeCategoryRepository(category), object())
    policy = service.get_policy_context("C1")
    assert policy.is_auto_resolution_candidate is False


@pytest.mark.parametrize(
    "sensitive",
    [0, 1, "true", "false", None],
)
def test_malformed_category_policy_flags_fail_closed(sensitive):
    category = FakeCategory(sensitive=sensitive)
    service = CategoryService(FakeCategoryRepository(category), object())
    from backend.app.services.exceptions import ServiceDataIntegrityError
    with pytest.raises(ServiceDataIntegrityError):
        service.get_policy_context("C1")


@pytest.mark.parametrize("sla_days", [True, 0, -1, None, "7", 7.5])
def test_malformed_category_sla_fail_closed(sla_days):
    category = FakeCategory(sla_days=sla_days)
    service = CategoryService(FakeCategoryRepository(category), object())
    from backend.app.services.exceptions import ServiceDataIntegrityError
    with pytest.raises(ServiceDataIntegrityError):
        service.get_policy_context("C1")
import pytest
