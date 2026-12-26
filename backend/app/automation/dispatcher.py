"""Outbox dispatcher sending signed immutable events to fixed n8n webhook routes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import uuid

import httpx
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..repositories.notification import ClaimedDelivery, NotificationRepository
from ..services.exceptions import ServiceUnavailableError
from ..services.grievance_policy import Clock, ensure_utc, utc_now
from ..services.notification_callbacks import compute_retry_delay_seconds
from .events import signature as sign_event_bytes

FIXED_WEBHOOK_ROUTES: dict[str, str] = {
    "citizen-demo": "/webhook/nyay-citizen",
    "supervisor-demo": "/webhook/nyay-supervisor",
    "department-demo": "/webhook/nyay-department",
}


@dataclass(frozen=True, slots=True)
class DispatchBatchSummary:
    """Safe, sanitized summary of a single dispatcher cycle."""

    recovered_leases: int
    reconciled_timeouts: int
    claimed: int
    awaiting_callback: int
    delivered_via_race: int
    retried: int
    reconciliation_required: int
    failed_config: int
    dead_lettered: int


class NotificationDispatcher:
    """Claims due deliveries with short DB transactions and dispatches via httpx outside locks."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        settings: Settings | None = None,
        http_client: httpx.Client | None = None,
        webhook_path_overrides: dict[str, str] | None = None,
        worker_id: str | None = None,
        clock: Clock = utc_now,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._http_client = http_client
        self._route_map = dict(FIXED_WEBHOOK_ROUTES)
        if webhook_path_overrides:
            # Permit controlled test path mapping strictly for known fixed aliases only.
            for alias, path in webhook_path_overrides.items():
                if alias not in FIXED_WEBHOOK_ROUTES:
                    raise ValueError(f"Unsupported notification alias override: {alias!r}")
                if not path.startswith("/"):
                    raise ValueError("Webhook path override must be a relative path starting with '/'.")
                self._route_map[alias] = path
        self._worker_id = worker_id or f"dispatcher-{uuid.uuid4().hex[:12]}"
        self._clock = clock
        self._rng = rng

    def _validate_runtime_secrets(self) -> str:
        event_secret = (
            self._settings.n8n_event_secret.get_secret_value().strip()
            if self._settings.n8n_event_secret is not None
            else ""
        )
        if not event_secret:
            raise ServiceUnavailableError("N8N_EVENT_SECRET must be configured for dispatch.")
        cb_secret = (
            self._settings.n8n_callback_secret.get_secret_value().strip()
            if self._settings.n8n_callback_secret is not None
            else ""
        )
        if cb_secret and cb_secret == event_secret:
            raise ServiceUnavailableError("N8N_EVENT_SECRET and N8N_CALLBACK_SECRET must be distinct.")
        return event_secret

    def _resolve_target_url(self, alias: str) -> tuple[str, str]:
        path = self._route_map.get(alias)
        if path is None:
            raise ValueError(f"Unapproved recipient alias: {alias!r}")
        header_val = self._settings.webhook_header_value_for_alias(alias)
        if not header_val:
            raise ServiceUnavailableError("N8N webhook header credential is missing.")
        return f"{self._settings.n8n_base_url}{path}", header_val

    def _build_signed_envelope(
        self,
        claimed: ClaimedDelivery,
        *,
        event_secret: str,
        timestamp: int,
    ) -> bytes:
        actual_hash = hashlib.sha256(
            claimed.canonical_payload.encode("utf-8")
        ).hexdigest()
        if actual_hash != claimed.payload_hash:
            raise ValueError("Outbox canonical payload hash mismatch.")
        sig = sign_event_bytes(
            claimed.canonical_payload.encode("utf-8"),
            timestamp,
            event_secret,
        )
        envelope = {
            "payload": claimed.canonical_payload,
            "timestamp": timestamp,
            "signature": sig,
        }
        return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def _post_to_n8n(
        self,
        client: httpx.Client,
        claimed: ClaimedDelivery,
        *,
        event_secret: str,
    ) -> tuple[str, int | None, str | None]:
        """Execute outbound HTTP POST with redirects disabled. Return (outcome, http_status, error_code)."""
        try:
            url, header_val = self._resolve_target_url(claimed.recipient_alias)
            timestamp = int(ensure_utc(self._clock()).timestamp())
            body = self._build_signed_envelope(
                claimed,
                event_secret=event_secret,
                timestamp=timestamp,
            )
        except Exception:
            return "CONFIG_ERROR", None, "WEBHOOK_CONFIG_INVALID"

        headers = {
            "Content-Type": "application/json",
            self._settings.n8n_webhook_header_name: header_val,
        }
        try:
            resp = client.post(
                url,
                content=body,
                headers=headers,
                timeout=self._settings.notification_http_timeout_seconds,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            return "RECONCILIATION_REQUIRED", None, "HTTP_TIMEOUT"
        except httpx.RequestError:
            return "RETRY", None, "HTTP_TRANSPORT_ERROR"

        code = resp.status_code
        if 200 <= code < 300:
            return "AWAITING_CALLBACK", code, None
        if code == 429:
            return "RETRY", code, "HTTP_429_RATE_LIMITED"
        if 500 <= code <= 599:
            return "RETRY", code, f"HTTP_{code}_UPSTREAM"
        return "CONFIG_ERROR", code, f"HTTP_{code}_CONFIG"

    def run_once(self) -> DispatchBatchSummary:
        """Execute one claim -> HTTP dispatch -> lease-fenced finalize cycle."""
        event_secret = self._validate_runtime_secrets()
        now = ensure_utc(self._clock())

        # Transaction 1: Recover expired leases, reconcile timed-out callbacks, and claim batch.
        claim_session = self._session_factory()
        try:
            repo = NotificationRepository(claim_session)
            recovered = repo.recover_expired_leases(now=now)
            reconciled = repo.reconcile_timed_out_callbacks(
                now=now,
                callback_timeout_seconds=self._settings.notification_callback_timeout_seconds,
            )
            claimed_items = repo.claim_due_deliveries(
                worker_id=self._worker_id,
                now=now,
                batch_size=self._settings.notification_batch_size,
                lease_seconds=self._settings.notification_lease_seconds,
            )
            claim_session.commit()
        except Exception:
            claim_session.rollback()
            raise
        finally:
            claim_session.close()

        if not claimed_items:
            return DispatchBatchSummary(
                recovered_leases=recovered,
                reconciled_timeouts=reconciled,
                claimed=0,
                awaiting_callback=0,
                delivered_via_race=0,
                retried=0,
                reconciliation_required=0,
                failed_config=0,
                dead_lettered=0,
            )

        # HTTP Phase: zero database sessions open!
        dispatched_outcomes: list[tuple[ClaimedDelivery, str, int | None, str | None]] = []
        if self._http_client is not None:
            for item in claimed_items:
                outcome, http_code, err_code = self._post_to_n8n(
                    self._http_client,
                    item,
                    event_secret=event_secret,
                )
                dispatched_outcomes.append((item, outcome, http_code, err_code))
        else:
            with httpx.Client(
                timeout=self._settings.notification_http_timeout_seconds,
                follow_redirects=False,
            ) as client:
                for item in claimed_items:
                    outcome, http_code, err_code = self._post_to_n8n(
                        client,
                        item,
                        event_secret=event_secret,
                    )
                    dispatched_outcomes.append((item, outcome, http_code, err_code))

        # Transaction 2: Finalize each claimed item monotonically & lease-fenced.
        fin_now = ensure_utc(self._clock())
        awaiting_cb = 0
        delivered_race = 0
        retried = 0
        reconcil_req = 0
        failed_cfg = 0
        dead_ltr = 0

        fin_session = self._session_factory()
        try:
            fin_repo = NotificationRepository(fin_session)
            for item, outcome, http_code, err_code in dispatched_outcomes:
                delivery = fin_repo.lock_delivery_by_delivery_id(item.delivery_id)
                if delivery is None:
                    continue
                attempt = fin_repo.get_latest_attempt(item.delivery_id)

                if delivery.status == "DELIVERED":
                    # Callback won the race while HTTP request was in flight; preserve DELIVERED.
                    if attempt is not None and attempt.completed_at is None:
                        attempt.completed_at = fin_now
                        attempt.http_status = http_code
                        attempt.result_status = "DELIVERED"
                    delivered_race += 1
                    continue

                if delivery.status != "PROCESSING" or delivery.lease_owner != self._worker_id:
                    # A newer callback or lease-recovery superseded this worker.
                    continue

                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.updated_at = fin_now

                if outcome == "AWAITING_CALLBACK":
                    delivery.status = "AWAITING_CALLBACK"
                    delivery.last_error_code = None
                    if attempt is not None:
                        attempt.completed_at = fin_now
                        attempt.http_status = http_code
                        attempt.result_status = "AWAITING_CALLBACK"
                    awaiting_cb += 1
                elif outcome == "RECONCILIATION_REQUIRED":
                    delivery.status = "RECONCILIATION_REQUIRED"
                    delivery.last_error_code = err_code or "HTTP_TIMEOUT"
                    if attempt is not None:
                        attempt.completed_at = fin_now
                        attempt.http_status = http_code
                        attempt.result_status = "RECONCILIATION_REQUIRED"
                        attempt.error_code = delivery.last_error_code
                    reconcil_req += 1
                elif outcome == "CONFIG_ERROR":
                    delivery.status = "FAILED"
                    delivery.next_attempt_at = None
                    delivery.last_error_code = err_code or "WEBHOOK_CONFIG_INVALID"
                    if attempt is not None:
                        attempt.completed_at = fin_now
                        attempt.http_status = http_code
                        attempt.result_status = "CONFIG_ERROR"
                        attempt.error_code = delivery.last_error_code
                    failed_cfg += 1
                else:
                    # Retriable failure (connection error / 429 / 5xx)
                    delivery.last_error_code = err_code or "DISPATCH_FAILED"
                    if delivery.attempt_count >= delivery.max_attempts:
                        delivery.status = "DEAD_LETTER"
                        delivery.next_attempt_at = None
                        if attempt is not None:
                            attempt.completed_at = fin_now
                            attempt.http_status = http_code
                            attempt.result_status = "DEAD_LETTER"
                            attempt.error_code = delivery.last_error_code
                        dead_ltr += 1
                    else:
                        delay = compute_retry_delay_seconds(
                            item.attempt_number,
                            base_seconds=self._settings.notification_retry_base_seconds,
                            max_seconds=self._settings.notification_retry_max_seconds,
                            rng=self._rng,
                        )
                        delivery.status = "RETRY_PENDING"
                        delivery.next_attempt_at = fin_now + timedelta(seconds=delay)
                        if attempt is not None:
                            attempt.completed_at = fin_now
                            attempt.http_status = http_code
                            attempt.result_status = "RETRY_SCHEDULED"
                            attempt.error_code = delivery.last_error_code
                        retried += 1
            fin_session.commit()
        except Exception:
            fin_session.rollback()
            raise
        finally:
            fin_session.close()

        return DispatchBatchSummary(
            recovered_leases=recovered,
            reconciled_timeouts=reconciled,
            claimed=len(claimed_items),
            awaiting_callback=awaiting_cb,
            delivered_via_race=delivered_race,
            retried=retried,
            reconciliation_required=reconcil_req,
            failed_config=failed_cfg,
            dead_lettered=dead_ltr,
        )
