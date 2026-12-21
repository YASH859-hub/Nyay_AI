from dataclasses import dataclass
from types import SimpleNamespace

from backend.app.repositories.pagination import build_page, PaginationRequest


@dataclass(frozen=True)
class FakeCategory:
    category_id: str = "C1"
    category: str = "Category"
    subcategory: str = "Subcategory"
    responsible_department_id: str = "D1"
    responsible_department: str = "Department"
    default_assignee: str = "Synthetic assignee"
    sla_days: int = 7
    sensitive: bool = False
    identity_hiding: bool = False
    default_priority: str = "LOW"
    auto_resolution_allowed: bool = True
    policy_note: str = "Synthetic policy note"


class FakeCategoryRepository:
    def __init__(self, item=None, items=()):
        self.item = item
        self.items = items

    def get_by_id(self, category_id):
        return self.item

    def list_all(self, filters=None, pagination=None):
        request = pagination or PaginationRequest()
        items = tuple(self.items)
        return build_page(request, len(items), items)

    def get_by_department(self, department_id, pagination=None):
        return self.list_all(pagination=pagination)

    def get_sensitive_categories(self, pagination=None):
        return self.list_all(pagination=pagination)

    def get_identity_hidden_categories(self, pagination=None):
        return self.list_all(pagination=pagination)

    def get_auto_resolution_candidates(self, pagination=None):
        return self.list_all(pagination=pagination)

    def get_with_department(self, category_id):
        department = SimpleNamespace(
            department_id="D1",
            department_name="Department",
            service_scope="District",
            jurisdiction_type="District-wide",
            jurisdiction_mapping="All 16 talukas",
            is_real_contact=False,
        )
        if self.item is None:
            return None
        return SimpleNamespace(
            category_id=self.item.category_id,
            responsible_department_id=self.item.responsible_department_id,
            responsible_department=self.item.responsible_department,
            department=department,
        )

    def exists(self, category_id):
        return self.item is not None


class FakeDepartmentRepository:
    def __init__(self, item=None, items=()):
        self.item = item
        self.items = items

    def get_by_id(self, department_id):
        return self.item

    def get_by_name(self, department_name):
        return self.item

    def list_all(self, pagination=None):
        request = pagination or PaginationRequest()
        items = tuple(self.items)
        return build_page(request, len(items), items)

    def get_by_taluka(self, taluka_name, pagination=None):
        return self.list_all(pagination)

    def department_covers_taluka(self, department_id, taluka_name):
        return True

    def get_with_categories(self, department_id):
        if self.item is None:
            return None
        return SimpleNamespace(
            department_id=self.item.department_id,
            department_name=self.item.department_name,
            service_scope=self.item.service_scope,
            jurisdiction_type=self.item.jurisdiction_type,
            jurisdiction_mapping=self.item.jurisdiction_mapping,
            categories=("C1", "C2"),
        )

    def exists(self, department_id):
        return self.item is not None
