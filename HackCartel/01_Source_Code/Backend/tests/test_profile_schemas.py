import uuid

from pydantic import ValidationError
import pytest

from backend.app.schemas.identity import PreferredLanguage
from backend.app.schemas.profile import (
    CitizenProfileResponse,
    CitizenProfileUpdateRequest,
)


@pytest.mark.parametrize(
    ("raw_name", "expected"),
    [
        ("Rahul Patil", "Rahul Patil"),
        ("संजय पाटील", "संजय पाटील"),
        ("आयशा शेख", "आयशा शेख"),
        ("Mohammed A. Khan", "Mohammed A. Khan"),
        ("  O'Connor-Deshmukh  ", "O'Connor-Deshmukh"),
        ("AB", "AB"),
        ("X" * 120, "X" * 120),
    ],
)
def test_valid_display_names_trimmed_and_unicode_preserved(raw_name, expected):
    req = CitizenProfileUpdateRequest(display_name=raw_name)
    assert req.display_name == expected


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        "A",
        " A ",
        "X" * 121,
        "Rahul\nPatil",
        "Rahul\x00Patil",
        123,
        True,
    ],
)
def test_invalid_display_names_rejected(bad_name):
    with pytest.raises(ValidationError):
        CitizenProfileUpdateRequest(display_name=bad_name)


@pytest.mark.parametrize("lang", ["mr", "hi", "en"])
def test_supported_preferred_languages_accepted(lang):
    req = CitizenProfileUpdateRequest(preferred_language=lang)
    assert req.preferred_language == PreferredLanguage(lang)


@pytest.mark.parametrize("bad_lang", ["fr", "MR", "", "de", 1])
def test_unsupported_preferred_languages_rejected(bad_lang):
    with pytest.raises(ValidationError):
        CitizenProfileUpdateRequest(preferred_language=bad_lang)


@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"display_name": None},
        {"preferred_language": None},
        {"taluka_name": None},
        {"display_name": "Rahul Patil", "taluka_name": None},
        {"taluka_name": "   "},
        {"taluka_name": "Nanded\n"},
        {"display_name": "Rahul Patil", "platform_role": "ADMIN"},
        {"department_role": "SUPERVISOR"},
        {"department_id": "D001"},
        {"department_memberships": []},
        {"user_id": str(uuid.uuid4())},
        {"id": str(uuid.uuid4())},
        {"is_active": False},
        {"created_at": "2026-01-01T00:00:00Z"},
        {"updated_at": "2026-01-01T00:00:00Z"},
        {"email": "user@example.invalid"},
        {"phone": "9999999999"},
        {"password": "secret"},
        {"profile_complete": True},
        {"missing_fields": []},
    ],
)
def test_empty_explicit_null_and_prohibited_fields_rejected(bad_payload):
    with pytest.raises(ValidationError):
        CitizenProfileUpdateRequest.model_validate(bad_payload)


def test_profile_schemas_redact_diagnostics_while_preserving_response_dump():
    uid = uuid.UUID("11111111-2222-4333-8444-555555555555")
    resp = CitizenProfileResponse(
        user_id=uid,
        display_name="संजय पाटील",
        preferred_language=PreferredLanguage.MARATHI,
        taluka_name="Nanded",
        profile_complete=True,
        missing_fields=(),
    )
    for text in (repr(resp), str(resp), f"{resp}", f"{resp!r}"):
        assert str(uid) not in text
        assert "संजय पाटील" not in text
        assert "Nanded" not in text

    req = CitizenProfileUpdateRequest(display_name="संजय पाटील", taluka_name="Nanded")
    for text in (repr(req), str(req)):
        assert "संजय पाटील" not in text
        assert "Nanded" not in text

    dumped = resp.model_dump(mode="json")
    assert dumped["user_id"] == str(uid)
    assert dumped["display_name"] == "संजय पाटील"
    assert dumped["taluka_name"] == "Nanded"
