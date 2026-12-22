from scripts.verify_identity import redact_sensitive_text


def test_database_url_is_redacted():
    assert redact_sensitive_text("DATABASE_URL=postgresql://secret") == "[REDACTED]"


def test_synthetic_identity_canaries_are_redacted():
    for value in (
        "secret-key",
        "access_token",
        "refresh_token",
        "aadhaar-number",
        "raw-email-address",
        "phone_number",
    ):
        assert redact_sensitive_text(value) == "[REDACTED]"


def test_normal_aggregate_labels_are_not_redacted():
    assert redact_sensitive_text("Profiles table") == "Profiles table"
