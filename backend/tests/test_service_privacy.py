from types import SimpleNamespace

from backend.app.services.department import DepartmentService
from backend.tests.service_fakes import FakeDepartmentRepository


def test_nested_department_serialization_has_no_contact_canaries():
    department = SimpleNamespace(
        department_id="D1",
        department_name="Department",
        service_scope="District",
        jurisdiction_type="District-wide",
        jurisdiction_mapping="All 16 talukas",
        contact_email_demo="CANARY_EMAIL",
        contact_channel="CANARY_PHONE",
        mock_webhook_id="CANARY_WEBHOOK",
        notes="CANARY_NOTES",
    )
    result = DepartmentService(FakeDepartmentRepository(department)).get_department("D1")
    dumped = result.model_dump()
    json_text = result.model_dump_json()
    assert "CANARY" not in str(dumped)
    assert "CANARY" not in json_text
