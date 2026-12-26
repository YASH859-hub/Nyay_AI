from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from backend.app.automation.events import DeliveryEvent, render_message, signature, verify
from backend.app.core.config import Settings
from backend.app.schemas.notification import (
    N8NCallbackEnvelope,
    N8NCallbackPayload,
    can_transition_delivery_status,
    strict_json_loads,
)
from backend.app.services.notification_outbox import build_delivery_event_payload


def test_settings_notification_defaults_and_security_constraints() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.notifications_enabled is False
    assert defaults.notification_dispatcher_enabled is False
    assert defaults.sla_monitor_enabled is False
    assert defaults.n8n_base_url == "http://n8n:5678"
    assert defaults.notification_channels == ["email", "sms", "whatsapp"]
    assert defaults.notification_max_attempts == 5

    # Reject identical event and callback secrets
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            n8n_event_secret="shared-secret-value",
            n8n_callback_secret="shared-secret-value",
        )

    # Reject embedded credentials or insecure non-local HTTP URLs
    with pytest.raises(ValidationError):
        Settings(_env_file=None, n8n_base_url="http://user:pass@n8n:5678")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, n8n_base_url="http://example.com:5678")

    # Allow HTTPS external or private service HTTP & ensure secrets never leak in repr()
    cfg = Settings(
        _env_file=None,
        app_env="production",
        cors_allowed_origins=["https://nyay.example"],
        n8n_base_url="https://n8n.nyaysaathi.example",
        n8n_event_secret="evt-super-secret",
        n8n_callback_secret="cb-super-secret",
        n8n_webhook_header_value="hdr-super-secret",
    )
    rendered = repr(cfg)
    assert "evt-super-secret" not in rendered
    assert "cb-super-secret" not in rendered
    assert "hdr-super-secret" not in rendered


def test_delivery_event_byte_serialization_utf8_localized_templates_and_privacy() -> None:
    locales_expected = {
        "mr": "तक्रार नोंदवली आहे.",
        "hi": "शिकायत दर्ज हो गई है।",
        "en": "Grievance registered.",
    }
    for locale, expected_msg in locales_expected.items():
        canonical, digest = build_delivery_event_payload(
            event_id="evt-001",
            action_key="reg:case1:citizen-demo",
            delivery_id="dlv-001",
            trace_id="trc-001",
            alias="citizen-demo",
            locale=locale,  # type: ignore[arg-type]
            template="grievance_registered",
            channel="whatsapp",
        )
        parsed = json.loads(canonical)
        assert set(parsed.keys()) == {
            "event_id",
            "action_key",
            "delivery_id",
            "trace_id",
            "alias",
            "locale",
            "template",
            "channel",
        }
        assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == digest
        evt = DeliveryEvent.model_validate_json(canonical)
        assert render_message(evt) == expected_msg
        ts = 1780000000
        sig = signature(canonical.encode("utf-8"), ts, "evt-secret")
        verify(canonical.encode("utf-8"), ts, sig, "evt-secret", ts + 10)


def test_strict_json_and_monotonic_delivery_status_matrix() -> None:
    with pytest.raises(ValueError):
        strict_json_loads('{"delivery_id":"d1","delivery_id":"d2"}')
    with pytest.raises(ValueError):
        strict_json_loads('{"x":NaN}')

    # Monotonic transition rules
    assert can_transition_delivery_status("PENDING", "PROCESSING") is True
    assert can_transition_delivery_status("PROCESSING", "AWAITING_CALLBACK") is True
    assert can_transition_delivery_status("AWAITING_CALLBACK", "RETRY_PENDING") is True
    assert can_transition_delivery_status("FAILED", "DELIVERED") is True
    assert can_transition_delivery_status("DEAD_LETTER", "DELIVERED") is True

    # Delivered must never regress
    for bad_target in (
        "PENDING",
        "PROCESSING",
        "AWAITING_CALLBACK",
        "RETRY_PENDING",
        "FAILED",
        "RECONCILIATION_REQUIRED",
        "DEAD_LETTER",
    ):
        assert can_transition_delivery_status("DELIVERED", bad_target) is False  # type: ignore[arg-type]

    env = N8NCallbackEnvelope(payload='{"delivery_id":"d1","status":"delivered"}', timestamp=100, signature="A" * 64)
    assert env.signature == "a" * 64
    with pytest.raises(ValidationError):
        N8NCallbackPayload(delivery_id="d1", status="unknown")  # type: ignore[arg-type]
