from __future__ import annotations

from datetime import UTC, datetime
import json
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.api.v1.callbacks import get_callback_service_builder
from backend.app.automation.events import signature
from backend.app.core.config import Settings
from backend.app.main import app
from backend.app.models.notification import (
    NotificationCallbackReceipt,
    NotificationDelivery,
    NotificationDeliveryAttempt,
)
from backend.app.services.notification_callbacks import NotificationCallbackService


class _MemoryCallbackRepo:
    def __init__(self, initial_deliveries: dict[str, NotificationDelivery] | None = None, *, raise_db_error: bool = False) -> None:
        self.deliveries: dict[str, NotificationDelivery] = initial_deliveries or {}
        self.attempts: dict[str, list[NotificationDeliveryAttempt]] = {}
        self.receipts: dict[str, NotificationCallbackReceipt] = {}
        self.committed = 0
        self.rolled_back = 0
        self._raise_db_error = raise_db_error

    def lock_delivery_by_delivery_id(self, delivery_id: str) -> NotificationDelivery | None:
        if self._raise_db_error:
            raise OperationalError("SELECT", {}, Exception("db down"))
        return self.deliveries.get(delivery_id)

    def get_latest_attempt(self, delivery_id: str) -> NotificationDeliveryAttempt | None:
        items = self.attempts.get(delivery_id) or []
        return items[-1] if items else None

    def get_receipt_by_fingerprint(self, fp: str) -> NotificationCallbackReceipt | None:
        return self.receipts.get(fp)

    def add_and_flush(self, instance: object) -> None:
        if isinstance(instance, NotificationCallbackReceipt):
            self.receipts[instance.receipt_fingerprint] = instance

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        self.rolled_back += 1


def _delivery(
    delivery_id: str = "dlv-cb-001",
    *,
    status: str = "AWAITING_CALLBACK",
    attempt_count: int = 1,
    max_attempts: int = 5,
    delivered_at: datetime | None = None,
) -> NotificationDelivery:
    now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    return NotificationDelivery(
        id=uuid.uuid4(),
        delivery_id=delivery_id,
        outbox_id=uuid.uuid4(),
        channel="sms",
        canonical_payload='{"delivery_id":"dlv-cb-001"}',
        payload_hash="a" * 64,
        status=status,
        attempt_count=attempt_count,
        max_attempts=max_attempts,
        last_attempt_at=now,
        delivered_at=delivered_at,
        created_at=now,
        updated_at=now,
    )


def _signed_body(
    *,
    delivery_id: str = "dlv-cb-001",
    status: str = "delivered",
    replay: bool = False,
    secret: str = "cb-secret-key",
    timestamp: int = 1780000000,
) -> bytes:
    inner = json.dumps(
        {"delivery_id": delivery_id, "status": status, "replay": replay},
        separators=(",", ":"),
    )
    sig = signature(inner.encode("utf-8"), timestamp, secret)
    return json.dumps(
        {"payload": inner, "timestamp": timestamp, "signature": sig}
    ).encode("utf-8")


def _settings(*, enabled: bool = True, cb_secret: str | None = "cb-secret-key", evt_secret: str | None = "evt-secret-key", max_bytes: int = 16384) -> Settings:
    return Settings(
        _env_file=None,
        notifications_enabled=enabled,
        n8n_event_secret=evt_secret,
        n8n_callback_secret=cb_secret,
        notification_callback_max_bytes=max_bytes,
    )


def test_callback_security_matrix_and_monotonic_state_transitions() -> None:
    fixed_now = datetime.fromtimestamp(1780000050, tz=UTC)
    dlv = _delivery()
    repo = _MemoryCallbackRepo({dlv.delivery_id: dlv})
    svc = NotificationCallbackService(
        repo,  # type: ignore[arg-type]
        settings=_settings(),
        clock=lambda: fixed_now,
        rng=lambda: 0.5,
    )

    from backend.app.api.dependencies import get_writable_db

    def _dummy_writable():
        yield SimpleNamespace()

    app.dependency_overrides[get_writable_db] = _dummy_writable
    app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: svc)

    try:
        with TestClient(app) as client:
            # 1. Valid delivered callback succeeds & returns minimal sanitized response
            ok_resp = client.post("/api/v1/callbacks/n8n", content=_signed_body())
            assert ok_resp.status_code == 200
            assert ok_resp.json() == {"accepted": True, "status": "delivered"}
            assert dlv.status == "DELIVERED"
            assert dlv.delivered_at == fixed_now
            assert len(repo.receipts) == 1

            # 2. Duplicate callback with same payload/timestamp is idempotent
            dup_resp = client.post("/api/v1/callbacks/n8n", content=_signed_body())
            assert dup_resp.status_code == 200
            assert dup_resp.json() == {"accepted": True, "status": "delivered"}
            assert len(repo.receipts) == 1

            # 3. Late 'failed' callback after 'delivered' preserves DELIVERED
            late_fail = client.post(
                "/api/v1/callbacks/n8n",
                content=_signed_body(status="failed", timestamp=1780000010),
            )
            assert late_fail.status_code == 200
            assert late_fail.json()["status"] == "delivered"
            assert dlv.status == "DELIVERED"

            # 4. Invalid signature / modified payload -> 401
            bad_sig = json.loads(_signed_body().decode())
            bad_sig["signature"] = "0" * 64
            assert client.post("/api/v1/callbacks/n8n", json=bad_sig).status_code == 401

            tampered = json.loads(_signed_body().decode())
            tampered["payload"] = '{"delivery_id":"dlv-cb-001","status":"failed","replay":false}'
            assert client.post("/api/v1/callbacks/n8n", json=tampered).status_code == 401

            # 5. Missing signature -> 422
            assert client.post("/api/v1/callbacks/n8n", json={"payload": "{}", "timestamp": 1780000000}).status_code == 422

            # 6. Expired timestamp (>300s past) and future timestamp (>300s ahead) -> 401
            assert client.post("/api/v1/callbacks/n8n", content=_signed_body(timestamp=1780000050 - 301)).status_code == 401
            assert client.post("/api/v1/callbacks/n8n", content=_signed_body(timestamp=1780000050 + 301)).status_code == 401

            # 7. Invalid JSON / duplicate keys / invalid timestamp type / invalid status -> 422
            assert client.post("/api/v1/callbacks/n8n", content=b"{bad json").status_code == 422
            assert client.post("/api/v1/callbacks/n8n", content=b'{"payload":"{}","payload":"{}"}').status_code == 422
            assert client.post("/api/v1/callbacks/n8n", json={"payload": "{}", "timestamp": "1780000000", "signature": "a" * 64}).status_code == 422
            assert client.post("/api/v1/callbacks/n8n", content=_signed_body(status="bogus")).status_code == 422

            # 8. Unknown delivery_id -> 404 without creating delivery rows
            unknown_resp = client.post("/api/v1/callbacks/n8n", content=_signed_body(delivery_id="unknown-999"))
            assert unknown_resp.status_code == 404
            assert "unknown-999" not in repo.deliveries

            # 9. Oversized payload -> 413
            oversize_svc = NotificationCallbackService(
                repo,  # type: ignore[arg-type]
                settings=_settings(max_bytes=1024),
                clock=lambda: fixed_now,
            )
            app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: oversize_svc)
            assert client.post("/api/v1/callbacks/n8n", content=b"x" * 1025).status_code == 413

            # 10. Unconfigured / missing secret / disabled -> 503 fail closed
            unconf_svc = NotificationCallbackService(repo, settings=_settings(enabled=False))  # type: ignore[arg-type]
            app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: unconf_svc)
            assert client.post("/api/v1/callbacks/n8n", content=_signed_body()).status_code == 503

            nosecret_svc = NotificationCallbackService(repo, settings=_settings(cb_secret=None))  # type: ignore[arg-type]
            app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: nosecret_svc)
            assert client.post("/api/v1/callbacks/n8n", content=_signed_body()).status_code == 503

            # 11. Database unavailability -> 503 sanitized error
            err_repo = _MemoryCallbackRepo(raise_db_error=True)
            err_svc = NotificationCallbackService(err_repo, settings=_settings(), clock=lambda: fixed_now)  # type: ignore[arg-type]
            app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: err_svc)
            err_resp = client.post("/api/v1/callbacks/n8n", content=_signed_body())
            assert err_resp.status_code == 503
            assert "OperationalError" not in err_resp.text
    finally:
        app.dependency_overrides.clear()


def test_callback_failed_to_delivered_upgrade_and_delayed_failure_suppression() -> None:
    now = datetime.fromtimestamp(1780000050, tz=UTC)
    dlv = _delivery("dlv-retry-1", status="AWAITING_CALLBACK", attempt_count=1, max_attempts=5)
    repo = _MemoryCallbackRepo({dlv.delivery_id: dlv})
    svc = NotificationCallbackService(repo, settings=_settings(), clock=lambda: now, rng=lambda: 0.5)  # type: ignore[arg-type]

    # 1. Valid failed callback transitions AWAITING_CALLBACK -> RETRY_PENDING
    ack1 = svc.process_raw_callback(_signed_body(delivery_id="dlv-retry-1", status="failed", timestamp=1780000010))
    assert ack1.status == "failed"
    assert dlv.status == "RETRY_PENDING"
    assert dlv.attempt_count == 1
    assert dlv.next_attempt_at is not None

    # 2. Delayed duplicate failure while already RETRY_PENDING does not burn attempt budget
    prev_next = dlv.next_attempt_at
    ack2 = svc.process_raw_callback(_signed_body(delivery_id="dlv-retry-1", status="failed", timestamp=1780000020))
    assert ack2.status == "failed"
    assert dlv.attempt_count == 1
    assert dlv.next_attempt_at == prev_next
    assert list(repo.receipts.values())[-1].processing_outcome == "DUPLICATE"

    # 3. Valid delivered callback after failed upgrades cleanly to DELIVERED
    ack3 = svc.process_raw_callback(_signed_body(delivery_id="dlv-retry-1", status="delivered", timestamp=1780000030))
    assert ack3.status == "delivered"
    assert dlv.status == "DELIVERED"
    assert dlv.delivered_at == now
    assert list(repo.receipts.values())[-1].processing_outcome == "UPGRADED_TO_DELIVERED"


def test_callback_undispatched_409_stale_failure_and_streaming_body_limit_no_db_session() -> None:
    from contextlib import contextmanager
    from datetime import timedelta

    from backend.app.api.dependencies import get_writable_session_opener
    from backend.app.api.v1.callbacks import get_callback_max_bytes
    from backend.app.services.exceptions import InvalidStatusTransitionError

    now = datetime.fromtimestamp(1780000200, tz=UTC)
    pending_dlv = _delivery("dlv-pending-0", status="PENDING", attempt_count=0)
    att2_dlv = _delivery("dlv-att2-0", status="AWAITING_CALLBACK", attempt_count=2, max_attempts=5)
    repo = _MemoryCallbackRepo(
        {
            pending_dlv.delivery_id: pending_dlv,
            att2_dlv.delivery_id: att2_dlv,
        }
    )
    repo.attempts[att2_dlv.delivery_id] = [
        NotificationDeliveryAttempt(
            id=uuid.uuid4(),
            delivery_id=att2_dlv.delivery_id,
            attempt_number=2,
            started_at=now - timedelta(seconds=10),
            result_status="AWAITING_CALLBACK",
            created_at=now - timedelta(seconds=10),
        )
    ]
    svc = NotificationCallbackService(repo, settings=_settings(), clock=lambda: now, rng=lambda: 0.5)  # type: ignore[arg-type]

    # 1. Undispatched PENDING delivery -> 409 Conflict, 0 receipts, no DELIVERED mutation
    try:
        svc.process_raw_callback(
            _signed_body(delivery_id="dlv-pending-0", status="delivered", timestamp=int(now.timestamp()))
        )
        raise AssertionError("Expected InvalidStatusTransitionError for PENDING delivery")
    except InvalidStatusTransitionError as exc:
        assert exc.status_code == 409
    assert pending_dlv.status == "PENDING"
    assert len(repo.receipts) == 0

    # 2. 40s-old stale failed callback preceding Attempt 2 started_at -> IGNORED_STALE
    stale_ack = svc.process_raw_callback(
        _signed_body(
            delivery_id="dlv-att2-0",
            status="failed",
            timestamp=int((now - timedelta(seconds=50)).timestamp()),
        )
    )
    assert stale_ack.status == "failed"
    assert att2_dlv.status == "AWAITING_CALLBACK"
    assert att2_dlv.attempt_count == 2
    assert list(repo.receipts.values())[-1].processing_outcome == "IGNORED_STALE"

    # 3. Bounded streaming size limit rejects BEFORE opening any database session
    session_opens = 0

    @contextmanager
    def _counting_opener():
        nonlocal session_opens
        session_opens += 1
        yield SimpleNamespace()

    app.dependency_overrides[get_writable_session_opener] = lambda: _counting_opener
    app.dependency_overrides[get_callback_service_builder] = lambda: (lambda _s: svc)
    app.dependency_overrides[get_callback_max_bytes] = lambda: 256
    try:
        with TestClient(app) as client:
            resp = client.post("/api/v1/callbacks/n8n", content=b"{" + b"x" * 300)
            assert resp.status_code == 413
            assert session_opens == 0

            bad_len = client.post(
                "/api/v1/callbacks/n8n",
                content=b"{}",
                headers={"Content-Length": "999999"},
            )
            assert bad_len.status_code == 413
            assert session_opens == 0
    finally:
        app.dependency_overrides.clear()
