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

    def _verify_and_renew_item_lease(self, item: ClaimedDelivery) -> str:
        """Short transaction before each HTTP POST verifying and extending this worker's lease.

        Returns 'DISPATCH' if still leased to this worker/attempt, 'DELIVERED_RACE' if already
        completed via callback, or 'SKIP_STALE' if lease expired or was superseded.
        """
        check_now = ensure_utc(self._clock())
        session = self._session_factory()
        try:
            repo = NotificationRepository(session)
            delivery = repo.lock_delivery_by_delivery_id(item.delivery_id)
            if delivery is None:
                session.rollback()
                return "SKIP_STALE"
            if delivery.status == "DELIVERED":
                attempt = (
                    repo.get_attempt_by_number(item.delivery_id, item.attempt_number)
                    if hasattr(repo, "get_attempt_by_number")
                    else repo.get_latest_attempt(item.delivery_id)
                )
                if (
                    attempt is not None
                    and attempt.attempt_number == item.attempt_number
                    and attempt.completed_at is None
                ):
                    attempt.completed_at = check_now
                    attempt.result_status = "DELIVERED"
                    session.commit()
                else:
                    session.rollback()
                return "DELIVERED_RACE"
            lease_expired = (
                delivery.lease_expires_at is not None
                and ensure_utc(delivery.lease_expires_at) <= check_now
            )
            if (
                delivery.status != "PROCESSING"
                or delivery.lease_owner != self._worker_id
                or delivery.attempt_count != item.attempt_number
                or lease_expired
            ):
                session.rollback()
                return "SKIP_STALE"

            delivery.lease_expires_at = check_now + timedelta(
                seconds=self._settings.notification_lease_seconds
            )
            delivery.updated_at = check_now
            session.commit()
            return "DISPATCH"
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _finalize_item(
        self,
        item: ClaimedDelivery,
        outcome: str,
        http_code: int | None,
        err_code: str | None,
    ) -> str | None:
        """Short attempt-and-lease-fenced transaction finalizing a single HTTP dispatch result."""
        fin_now = ensure_utc(self._clock())
        fin_session = self._session_factory()
        try:
            fin_repo = NotificationRepository(fin_session)
            delivery = fin_repo.lock_delivery_by_delivery_id(item.delivery_id)
            if delivery is None:
                fin_session.rollback()
                return None
            attempt = (
                fin_repo.get_attempt_by_number(item.delivery_id, item.attempt_number)
                if hasattr(fin_repo, "get_attempt_by_number")
                else fin_repo.get_latest_attempt(item.delivery_id)
            )
            if attempt is not None and attempt.attempt_number != item.attempt_number:
                attempt = None

            if delivery.status == "DELIVERED":
                if attempt is not None and attempt.completed_at is None:
                    attempt.completed_at = fin_now
                    attempt.http_status = http_code
                    attempt.result_status = "DELIVERED"
                fin_session.commit()
                return "delivered_via_race"

            if (
                delivery.status != "PROCESSING"
                or delivery.lease_owner != self._worker_id
                or delivery.attempt_count != item.attempt_number
            ):
                fin_session.rollback()
                return None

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
                fin_session.commit()
                return "awaiting_callback"

            if outcome == "RECONCILIATION_REQUIRED":
                delivery.status = "RECONCILIATION_REQUIRED"
                delivery.last_error_code = err_code or "HTTP_TIMEOUT"
                if attempt is not None:
                    attempt.completed_at = fin_now
                    attempt.http_status = http_code
                    attempt.result_status = "RECONCILIATION_REQUIRED"
                    attempt.error_code = delivery.last_error_code
                fin_session.commit()
                return "reconciliation_required"

            if outcome == "CONFIG_ERROR":
                delivery.status = "FAILED"
                delivery.next_attempt_at = None
                delivery.last_error_code = err_code or "WEBHOOK_CONFIG_INVALID"
                if attempt is not None:
                    attempt.completed_at = fin_now
                    attempt.http_status = http_code
                    attempt.result_status = "CONFIG_ERROR"
                    attempt.error_code = delivery.last_error_code
                fin_session.commit()
                return "failed_config"

            delivery.last_error_code = err_code or "DISPATCH_FAILED"
            if delivery.attempt_count >= delivery.max_attempts:
                delivery.status = "DEAD_LETTER"
                delivery.next_attempt_at = None
                if attempt is not None:
                    attempt.completed_at = fin_now
                    attempt.http_status = http_code
                    attempt.result_status = "DEAD_LETTER"
                    attempt.error_code = delivery.last_error_code
                fin_session.commit()
                return "dead_lettered"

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
            fin_session.commit()
            return "retried"
        except Exception:
            fin_session.rollback()
            raise
        finally:
            fin_session.close()

    def _dispatch_items_with_client(
        self,
        client: httpx.Client,
        claimed_items: list[ClaimedDelivery],
        *,
        event_secret: str,
    ) -> dict[str, int]:
        counts = {
            "awaiting_callback": 0,
            "delivered_via_race": 0,
            "retried": 0,
            "reconciliation_required": 0,
            "failed_config": 0,
            "dead_lettered": 0,
        }
        for item in claimed_items:
            lease_state = self._verify_and_renew_item_lease(item)
            if lease_state == "DELIVERED_RACE":
                counts["delivered_via_race"] += 1
                continue
            if lease_state != "DISPATCH":
                continue

            outcome, http_code, err_code = self._post_to_n8n(
                client,
                item,
                event_secret=event_secret,
            )
            finalized = self._finalize_item(item, outcome, http_code, err_code)
            if finalized is not None:
                counts[finalized] += 1
        return counts

    def run_once(self) -> DispatchBatchSummary:
        """Execute one claim -> per-item lease-renew + HTTP -> lease-fenced finalize cycle."""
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

        if self._http_client is not None:
            counts = self._dispatch_items_with_client(
                self._http_client,
                claimed_items,
                event_secret=event_secret,
            )
        else:
            with httpx.Client(
                timeout=self._settings.notification_http_timeout_seconds,
                follow_redirects=False,
            ) as client:
                counts = self._dispatch_items_with_client(
                    client,
                    claimed_items,
                    event_secret=event_secret,
                )

        return DispatchBatchSummary(
            recovered_leases=recovered,
            reconciled_timeouts=reconciled,
            claimed=len(claimed_items),
            awaiting_callback=counts["awaiting_callback"],
            delivered_via_race=counts["delivered_via_race"],
            retried=counts["retried"],
            reconciliation_required=counts["reconciliation_required"],
            failed_config=counts["failed_config"],
            dead_lettered=counts["dead_lettered"],
        )
