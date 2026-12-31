"""Authenticated machine-to-machine n8n callback verification & monotonic status persistence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import hashlib
import random

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from ..automation.events import verify as verify_hmac_signature
from ..core.config import Settings, get_settings
from ..models.notification import NotificationCallbackReceipt
from ..repositories.notification import NotificationRepository
from ..schemas.notification import (
    N8NCallbackAckResponse,
    N8NCallbackEnvelope,
    N8NCallbackPayload,
    strict_json_loads,
)
from .exceptions import (
    GrievanceApplicationError,
    InvalidStatusTransitionError,
    ResourceNotFoundError,
    ServiceUnavailableError,
    ServiceValidationError,
)
from .grievance_policy import Clock, ensure_utc, utc_now


def compute_retry_delay_seconds(
    attempt_number: int,
    *,
    base_seconds: int = 30,
    max_seconds: int = 1800,
    rng: Callable[[], float] | None = None,
) -> float:
    """Compute bounded exponential backoff with deterministic/injectable +/-20% jitter."""
    exponent = max(0, int(attempt_number) - 1)
    raw = min(max_seconds, base_seconds * (2**exponent))
    rand_fn = rng if rng is not None else random.random
    # Factor in [0.8, 1.2] bounded above by max_seconds
    jitter = 0.8 + 0.4 * max(0.0, min(1.0, float(rand_fn())))
    return min(float(max_seconds), float(raw) * jitter)


class NotificationCallbackService:
    """Verify signed n8n simulator callbacks and persist monotonic delivery transitions."""

    def __init__(
        self,
        repository: NotificationRepository,
        *,
        settings: Settings | None = None,
        clock: Clock = utc_now,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self._repo = repository
        self._settings = settings or get_settings()
        self._clock = clock
        self._rng = rng

    def _validate_callback_configuration(self) -> str:
        if not (
            self._settings.notifications_enabled
            or self._settings.notification_dispatcher_enabled
        ):
            raise ServiceUnavailableError("Notification callbacks are disabled.")

        cb_secret = (
            self._settings.n8n_callback_secret.get_secret_value().strip()
            if self._settings.n8n_callback_secret is not None
            else ""
        )
        if not cb_secret:
            raise ServiceUnavailableError("Notification callback secret is not configured.")

        event_secret = (
            self._settings.n8n_event_secret.get_secret_value().strip()
            if self._settings.n8n_event_secret is not None
            else ""
        )
        if event_secret and event_secret == cb_secret:
            raise ServiceUnavailableError("Callback and event signing secrets must be distinct.")
        return cb_secret

    def process_raw_callback(self, raw_body: bytes) -> N8NCallbackAckResponse:
        # 1. Fail closed if notification callback handling is disabled or misconfigured.
        callback_secret = self._validate_callback_configuration()

        # 2. Enforce strictly bounded request size before parsing JSON.
        if len(raw_body) > self._settings.notification_callback_max_bytes:
            raise GrievanceApplicationError(
                "Callback request exceeds maximum allowed size.",
                status_code=413,
                error_code="PAYLOAD_TOO_LARGE",
            )
        if not raw_body:
            raise ServiceValidationError("Callback request body must not be empty.")

        # 3. Parse outer JSON envelope strictly (rejects malformed JSON, duplicate keys, NaN).
        try:
            outer_obj = strict_json_loads(raw_body)
            envelope = N8NCallbackEnvelope.model_validate(outer_obj)
        except (ValueError, UnicodeDecodeError, ValidationError):
            raise ServiceValidationError("Callback envelope is invalid.") from None

        # 4. Authenticate HMAC-SHA256 signature and 5-minute freshness BEFORE trusting inner payload.
        now = ensure_utc(self._clock())
        now_epoch = int(now.timestamp())
        try:
            payload_bytes = envelope.payload.encode("utf-8")
            verify_hmac_signature(
                payload_bytes,
                envelope.timestamp,
                envelope.signature,
                callback_secret,
                now_epoch,
            )
        except (ValueError, UnicodeEncodeError):
            raise GrievanceApplicationError(
                "Callback signature is invalid or expired.",
                status_code=401,
                error_code="CALLBACK_AUTHENTICATION_FAILED",
            ) from None

        # 5. Strictly parse inner callback JSON payload.
        try:
            inner_obj = strict_json_loads(envelope.payload)
            payload = N8NCallbackPayload.model_validate(inner_obj)
        except (ValueError, ValidationError):
            raise ServiceValidationError("Callback payload is invalid.") from None

        # Receipt fingerprint excludes raw signature / secrets.
        attempt_marker = f":{payload.attempt_number}" if payload.attempt_number is not None else ""
        receipt_fingerprint = hashlib.sha256(
            f"{payload.delivery_id}:{envelope.timestamp}:{payload.status}:{payload.replay}{attempt_marker}".encode(
                "utf-8"
            )
        ).hexdigest()

        try:
            # 6. Lock authorized delivery (never auto-creates deliveries for unknown IDs).
            delivery = self._repo.lock_delivery_by_delivery_id(payload.delivery_id)
            if delivery is None:
                self._repo.rollback()
                raise ResourceNotFoundError("Notification delivery was not found.")

            # 7. Idempotent replay detection on existing receipt fingerprint.
            existing_receipt = self._repo.get_receipt_by_fingerprint(receipt_fingerprint)
            if existing_receipt is not None:
                self._repo.rollback()
                ack_status = "delivered" if delivery.status == "DELIVERED" else payload.status
                return N8NCallbackAckResponse(accepted=True, status=ack_status)  # type: ignore[arg-type]

            # Never accept callbacks for deliveries that have not been dispatched yet.
            if delivery.attempt_count == 0 or delivery.status == "PENDING":
                self._repo.rollback()
                raise InvalidStatusTransitionError(
                    "Notification delivery has not been dispatched yet."
                )

            attempt = self._repo.get_latest_attempt(delivery.delivery_id)
            is_stale_failure = False
            if payload.status == "failed":
                if (
                    payload.attempt_number is not None
                    and payload.attempt_number < delivery.attempt_count
                ):
                    is_stale_failure = True
                elif attempt is not None:
                    attempt_started_epoch = int(ensure_utc(attempt.started_at).timestamp())
                    if envelope.timestamp < attempt_started_epoch - 5:
                        is_stale_failure = True

            if delivery.status == "DELIVERED":
                # 8a. Terminal DELIVERED cannot regress even on failed callback.
                outcome = "IGNORED_TERMINAL"
                ack_status = "delivered"
            elif payload.status == "delivered":
                # 8b. Apply or upgrade to terminal DELIVERED cleanly.
                outcome = (
                    "UPGRADED_TO_DELIVERED"
                    if delivery.status
                    in {"FAILED", "RETRY_PENDING", "RECONCILIATION_REQUIRED", "DEAD_LETTER"}
                    else "APPLIED"
                )
                delivery.status = "DELIVERED"
                delivery.delivered_at = now
                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.next_attempt_at = None
                delivery.last_error_code = None
                delivery.updated_at = now
                if attempt is not None and attempt.callback_received_at is None:
                    attempt.callback_received_at = now
                    attempt.completed_at = attempt.completed_at or now
                    attempt.result_status = "DELIVERED"
                ack_status = "delivered"
            elif is_stale_failure:
                # 8c. Stale failure from an earlier attempt must never regress current attempt.
                outcome = "IGNORED_STALE"
                ack_status = "failed"
            else:
                # 8d. Current-attempt 'failed': handle in-flight vs delayed failure conservatively.
                ack_status = "failed"
                if delivery.status in {"PROCESSING", "AWAITING_CALLBACK", "RECONCILIATION_REQUIRED"}:
                    delivery.lease_owner = None
                    delivery.lease_expires_at = None
                    delivery.last_error_code = "CHANNEL_DELIVERY_FAILED"
                    delivery.updated_at = now
                    if delivery.attempt_count >= delivery.max_attempts:
                        delivery.status = "DEAD_LETTER"
                        delivery.next_attempt_at = None
                        outcome = "DEAD_LETTERED"
                        if attempt is not None:
                            attempt.callback_received_at = now
                            attempt.completed_at = attempt.completed_at or now
                            attempt.result_status = "DEAD_LETTER"
                            attempt.error_code = "CHANNEL_DELIVERY_FAILED"
                    else:
                        delay = compute_retry_delay_seconds(
                            max(1, delivery.attempt_count),
                            base_seconds=self._settings.notification_retry_base_seconds,
                            max_seconds=self._settings.notification_retry_max_seconds,
                            rng=self._rng,
                        )
                        delivery.status = "RETRY_PENDING"
                        delivery.next_attempt_at = now + timedelta(seconds=delay)
                        outcome = "RETRY_SCHEDULED"
                        if attempt is not None:
                            attempt.callback_received_at = now
                            attempt.completed_at = attempt.completed_at or now
                            attempt.result_status = "RETRY_SCHEDULED"
                            attempt.error_code = "CHANNEL_DELIVERY_FAILED"
                else:
                    # Delayed failure arriving after retry already scheduled/terminal -> do not burn attempts.
                    outcome = "DUPLICATE"

            self._repo.add_and_flush(
                NotificationCallbackReceipt(
                    delivery_id=delivery.delivery_id,
                    receipt_fingerprint=receipt_fingerprint,
                    reported_status=payload.status,
                    callback_timestamp=envelope.timestamp,
                    replay_flag=bool(payload.replay),
                    processing_outcome=outcome,
                    received_at=now,
                )
            )
            self._repo.commit()
            return N8NCallbackAckResponse(accepted=True, status=ack_status)  # type: ignore[arg-type]
        except (
            GrievanceApplicationError,
            ResourceNotFoundError,
            ServiceValidationError,
            ServiceUnavailableError,
        ):
            raise
        except SQLAlchemyError:
            self._repo.rollback()
            raise ServiceUnavailableError(
                "Notification persistence service is temporarily unavailable."
            ) from None
