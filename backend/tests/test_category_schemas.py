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
