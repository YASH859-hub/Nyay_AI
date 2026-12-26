"""Transactional notification outbox builder preserving atomic grievance commits and zero PII."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
import hashlib
import uuid

from sqlalchemy.orm import Session

from ..automation.events import DeliveryEvent
from ..core.config import Settings, get_settings
from ..models.notification import NotificationDelivery, NotificationOutbox
from ..repositories.notification import NotificationRepository
from ..schemas.notification import (
    NotificationChannel,
    NotificationEventType,
    NotificationLocale,
    NotificationRecipientAlias,
    NotificationTemplate,
)

DEFAULT_NOTIFICATION_CHANNELS: tuple[NotificationChannel, ...] = (
    "email",
    "sms",
    "whatsapp",
)
_ALLOWED_LOCALES = frozenset({"mr", "hi", "en"})


def _safe_trace_id(raw_trace_id: str | None) -> str:
    if raw_trace_id and raw_trace_id.strip():
        cleaned = raw_trace_id.strip()[:100]
        if cleaned:
            return cleaned
    return f"trc-{uuid.uuid4().hex[:24]}"


def _normalize_locale(raw_locale: str | None) -> NotificationLocale:
    if raw_locale:
        norm = raw_locale.strip().casefold()
        if norm in _ALLOWED_LOCALES:
            return norm  # type: ignore[return-value]
    return "en"


def build_delivery_event_payload(
    *,
    event_id: str,
    action_key: str,
    delivery_id: str,
    trace_id: str,
    alias: NotificationRecipientAlias,
    locale: NotificationLocale,
    template: NotificationTemplate,
    channel: NotificationChannel,
) -> tuple[str, str]:
    """Serialize Raj's DeliveryEvent contract deterministically and compute SHA-256."""
    event = DeliveryEvent(
        event_id=event_id,
        action_key=action_key,
        delivery_id=delivery_id,
        trace_id=trace_id,
        alias=alias,
        locale=locale,
        template=template,
        channel=channel,
    )
    canonical_json = event.model_dump_json()
    digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    return canonical_json, digest


class NotificationOutboxService:
    """Enqueues authorized notification intents and per-channel deliveries inside caller transactions.

    Never commits independently and emits zero DB writes when ``enabled=False``.
    """

    def __init__(
        self,
        session: Session,
        *,
        enabled: bool | None = None,
        settings: Settings | None = None,
        channels: Sequence[NotificationChannel] | None = None,
        max_attempts: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        resolved_settings = settings or get_settings()
        self._repo = NotificationRepository(session)
        self._enabled = (
            resolved_settings.notifications_enabled if enabled is None else bool(enabled)
        )
        raw_channels = (
            list(channels)
            if channels is not None
            else list(resolved_settings.notification_channels)
        )
        self._channels: tuple[NotificationChannel, ...] = tuple(
            ch for ch in raw_channels if ch in {"email", "sms", "whatsapp"}  # type: ignore[misc]
        ) or DEFAULT_NOTIFICATION_CHANNELS
        self._max_attempts = (
            int(max_attempts)
            if max_attempts is not None
            else resolved_settings.notification_max_attempts
        )
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return self._enabled

    def enqueue_intent(
        self,
        *,
        action_key: str,
        grievance_id: uuid.UUID | None,
        source_event_id: uuid.UUID | None,
        event_type: NotificationEventType,
        recipient_alias: NotificationRecipientAlias,
        preferred_language: str | None,
        template: NotificationTemplate,
        is_sensitive_masked: bool = False,
        trace_id: str | None = None,
        channels: Sequence[NotificationChannel] | None = None,
        occurred_at: datetime | None = None,
    ) -> NotificationOutbox | None:
        """Create idempotent outbox intent + independent per-channel deliveries without committing."""
        if not self._enabled:
            return None

        cleaned_action = action_key.strip()
        if not cleaned_action or len(cleaned_action) > 100:
            raise ValueError("action_key must be between 1 and 100 characters.")

        now = occurred_at or (self._clock() if self._clock is not None else datetime.now().astimezone())
        event_id = f"evt-{uuid.uuid4().hex[:24]}"
        safe_trace = _safe_trace_id(trace_id)
        locale = _normalize_locale(preferred_language)
        selected_channels = tuple(channels) if channels is not None else self._channels

        outbox = NotificationOutbox(
            id=uuid.uuid4(),
            event_id=event_id,
            action_key=cleaned_action,
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type=event_type,
            recipient_alias=recipient_alias,
            preferred_language=locale,
            template=template,
            trace_id=safe_trace,
            is_sensitive_masked=bool(is_sensitive_masked),
            created_at=now,
            updated_at=now,
        )
        deliveries: list[NotificationDelivery] = []
        for ch in selected_channels:
            delivery_id = f"dlv-{uuid.uuid4().hex[:24]}"
            canonical_payload, digest = build_delivery_event_payload(
                event_id=event_id,
                action_key=cleaned_action,
                delivery_id=delivery_id,
                trace_id=safe_trace,
                alias=recipient_alias,
                locale=locale,
                template=template,
                channel=ch,
            )
            deliveries.append(
                NotificationDelivery(
                    delivery_id=delivery_id,
                    outbox_id=outbox.id,
                    channel=ch,
                    canonical_payload=canonical_payload,
                    payload_hash=digest,
                    status="PENDING",
                    attempt_count=0,
                    max_attempts=self._max_attempts,
                    next_attempt_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

        saved_outbox, _, _ = self._repo.create_outbox_with_deliveries(
            outbox=outbox,
            deliveries=deliveries,
        )
        return saved_outbox

    def enqueue_grievance_registered(
        self,
        *,
        grievance_id: uuid.UUID,
        source_event_id: uuid.UUID | None,
        preferred_language: str | None,
        is_sensitive_masked: bool,
        trace_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> NotificationOutbox | None:
        return self.enqueue_intent(
            action_key=f"reg:{grievance_id.hex}:citizen-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="GRIEVANCE_REGISTERED",
            recipient_alias="citizen-demo",
            preferred_language=preferred_language,
            template="grievance_registered",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )

    def enqueue_grievance_assigned(
        self,
        *,
        grievance_id: uuid.UUID,
        source_event_id: uuid.UUID | None,
        grievance_version: int,
        preferred_language: str | None,
        is_sensitive_masked: bool,
        trace_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> tuple[NotificationOutbox | None, NotificationOutbox | None]:
        citizen_item = self.enqueue_intent(
            action_key=f"asg:{grievance_id.hex}:v{grievance_version}:citizen-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="GRIEVANCE_ASSIGNED",
            recipient_alias="citizen-demo",
            preferred_language=preferred_language,
            template="grievance_assigned",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )
        dept_item = self.enqueue_intent(
            action_key=f"asg:{grievance_id.hex}:v{grievance_version}:department-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="GRIEVANCE_ASSIGNED",
            recipient_alias="department-demo",
            preferred_language="en",
            template="grievance_assigned",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )
        return citizen_item, dept_item

    def enqueue_resolution_proposed(
        self,
        *,
        grievance_id: uuid.UUID,
        source_event_id: uuid.UUID | None,
        resolution_cycle: int,
        preferred_language: str | None,
        is_sensitive_masked: bool,
        trace_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> NotificationOutbox | None:
        return self.enqueue_intent(
            action_key=f"res:{grievance_id.hex}:c{resolution_cycle}:citizen-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="RESOLUTION_PROPOSED",
            recipient_alias="citizen-demo",
            preferred_language=preferred_language,
            template="resolution_proposed",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )

    def enqueue_grievance_reopened(
        self,
        *,
        grievance_id: uuid.UUID,
        reopening_id: uuid.UUID,
        source_event_id: uuid.UUID | None,
        preferred_language: str | None,
        is_sensitive_masked: bool,
        trace_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> tuple[NotificationOutbox | None, NotificationOutbox | None]:
        citizen_item = self.enqueue_intent(
            action_key=f"reop:{reopening_id.hex}:citizen-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="GRIEVANCE_REOPENED",
            recipient_alias="citizen-demo",
            preferred_language=preferred_language,
            template="grievance_reopened",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )
        supervisor_item = self.enqueue_intent(
            action_key=f"reop:{reopening_id.hex}:supervisor-demo",
            grievance_id=grievance_id,
            source_event_id=source_event_id,
            event_type="GRIEVANCE_REOPENED",
            recipient_alias="supervisor-demo",
            preferred_language="en",
            template="grievance_reopened",
            is_sensitive_masked=is_sensitive_masked,
            trace_id=trace_id,
            occurred_at=occurred_at,
        )
        return citizen_item, supervisor_item
