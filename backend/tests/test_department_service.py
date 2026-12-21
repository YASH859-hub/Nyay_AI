from types import SimpleNamespace

from backend.app.services.department import DepartmentService
from backend.tests.service_fakes import FakeDepartmentRepository


def test_department_lookup_excludes_contact_fields():
    department = SimpleNamespace(
        department_id="D1",
        department_name="Department",
        service_scope="District",
        jurisdiction_type="District-wide",
        jurisdiction_mapping="All 16 talukas",
        is_real_contact=False,
    )
    service = DepartmentService(FakeDepartmentRepository(department))
    result = service.get_department("D1")
    dumped = result.model_dump()
    assert "contact_email_demo" not in dumped
    assert "mock_webhook_id" not in dumped
    assert dumped["department_id"] == "D1"


def test_department_categories_use_ids_only():
    department = SimpleNamespace(
        department_id="D1",
        department_name="Department",
        service_scope="District",
        jurisdiction_type="District-wide",
        jurisdiction_mapping="All 16 talukas",
    )
    service = DepartmentService(FakeDepartmentRepository(department))
    result = service.get_department_with_categories("D1")
    assert result.category_ids == ("C1", "C2")
