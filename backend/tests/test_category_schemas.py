import pytest
from pydantic import ValidationError

from backend.app.schemas.category import CategoryPolicyContext


@pytest.mark.parametrize(
    ("sensitive", "hidden", "allowed", "candidate"),
    [
        (True, False, True, False),
        (False, True, True, False),
        (False, False, False, False),
        (False, False, True, True),
    ],
)
def test_category_candidate_metadata(sensitive, hidden, allowed, candidate):
    context = CategoryPolicyContext(
        category_id="C1",
        responsible_department_id="D1",
        sla_days=7,
        default_priority="LOW",
        sensitive=sensitive,
        identity_hiding=hidden,
        auto_resolution_allowed=allowed,
        policy_note="Synthetic policy note",
        is_auto_resolution_candidate=candidate,
    )
    assert context.is_auto_resolution_candidate is candidate


def test_category_candidate_rejects_inconsistent_metadata():
    with pytest.raises(ValidationError):
        CategoryPolicyContext(
            category_id="C1",
            responsible_department_id="D1",
            sla_days=7,
            default_priority="LOW",
            sensitive=True,
            identity_hiding=False,
            auto_resolution_allowed=True,
            policy_note="Synthetic policy note",
            is_auto_resolution_candidate=True,
        )


@pytest.mark.parametrize(
    "value",
    [0, 1, "true", "false", "0", "1", None],
)
@pytest.mark.parametrize("field_name", ["sensitive", "identity_hiding", "auto_resolution_allowed"])
def test_category_detail_rejects_malformed_policy_flags(field_name, value):
    values = {
        "category_id": "C1",
        "category": "Category",
        "subcategory": "Subcategory",
        "responsible_department_id": "D1",
        "responsible_department": "Department",
        "sla_days": 7,
        "default_priority": "LOW",
        "sensitive": False,
        "identity_hiding": False,
        "auto_resolution_allowed": True,
    }
    values[field_name] = value
    from backend.app.schemas.category import CategoryDetail
    with pytest.raises(ValidationError):
        CategoryDetail(**values)


@pytest.mark.parametrize("sla_days", [True, 0, -1, None, 1.5, "7"])
def test_category_detail_rejects_malformed_sla(sla_days):
    from backend.app.schemas.category import CategoryDetail
    with pytest.raises(ValidationError):
        CategoryDetail(
            category_id="C1",
            category="Category",
            subcategory="Subcategory",
            responsible_department_id="D1",
            responsible_department="Department",
            sla_days=sla_days,
            default_priority="LOW",
            sensitive=False,
            identity_hiding=False,
            auto_resolution_allowed=True,
        )
