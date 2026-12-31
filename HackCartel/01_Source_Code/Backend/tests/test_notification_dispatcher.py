from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from typing import Any
import uuid

import httpx

from backend.app.automation.dispatcher import NotificationDispatcher
from backend.app.automation.events import DeliveryEvent, verify
from backend.app.core.config import Settings
from backend.app.models.notification import (
    NotificationDelivery,
    NotificationDeliveryAttempt,
    NotificationOutbox,
)


class _FakeDispatcherSession:
    """In-memory transactional store simulating NotificationRepository claim & finalize locks."""

    def __init__(self, store: dict[str, Any]) -> None:
        self._store = store

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _make_item(
    *,
    alias: str = "citizen-demo",
    channel: str = "sms",
    locale: str = "mr",
    template: str = "grievance_registered",
    status: str = "PENDING",
    attempt_count: int = 0,
    max_attempts: int = 5,
    lease_owner: str | None = None,
    lease_expires_at: datetime | None = None,
    last_attempt_at: datetime | None = None,
) -> tuple[NotificationOutbox, NotificationDelivery]:
    now = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)
    oid = uuid.uuid4()
    did = f"dlv-{uuid.uuid4().hex[:12]}"
    eid = f"evt-{uuid.uuid4().hex[:12]}"
    ak = f"reg:{uuid.uuid4().hex[:12]}:{alias}"
    trc = f"trc-{uuid.uuid4().hex[:12]}"
    raw = DeliveryEvent(
        event_id=eid,
        action_key=ak,
        delivery_id=did,
        trace_id=trc,
        alias=alias,  # type: ignore[arg-type]
        locale=locale,  # type: ignore[arg-type]
        template=template,  # type: ignore[arg-type]
        channel=channel,  # type: ignore[arg-type]
    ).model_dump_json()
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    outbox = NotificationOutbox(
        id=oid,
        event_id=eid,
        action_key=ak,
        event_type="GRIEVANCE_REGISTERED",
        recipient_alias=alias,
        preferred_language=locale,
        template=template,
        trace_id=trc,
        created_at=now,
        updated_at=now,
    )
    dlv = NotificationDelivery(
        id=uuid.uuid4(),
        delivery_id=did,
        outbox_id=oid,
        channel=channel,
        canonical_payload=raw,
        payload_hash=digest,
        status=status,
        attempt_count=attempt_count,
        max_attempts=max_attempts,
        lease_owner=lease_owner,
        lease_expires_at=lease_expires_at,
        last_attempt_at=last_attempt_at,
        created_at=now,
        updated_at=now,
    )
    return outbox, dlv


def _install_fake_repo(monkeypatch: Any, store: dict[str, Any]) -> None:
    from backend.app.repositories.notification import ClaimedDelivery

    class _FakeRepo:
        def __init__(self, _session: Any) -> None:
            self._s = store

        def recover_expired_leases(self, *, now: datetime) -> int:
            cnt = 0
            for dlv in self._s["deliveries"].values():
                if dlv.status == "PROCESSING" and dlv.lease_expires_at and dlv.lease_expires_at <= now:
                    dlv.lease_owner = None
                    dlv.lease_expires_at = None
                    dlv.last_error_code = "WORKER_LEASE_EXPIRED"
                    if dlv.attempt_count >= dlv.max_attempts:
                        dlv.status = "DEAD_LETTER"
                    else:
                        dlv.status = "RETRY_PENDING"
                        dlv.next_attempt_at = now
                    cnt += 1
            return cnt

        def reconcile_timed_out_callbacks(self, *, now: datetime, callback_timeout_seconds: int) -> int:
            cutoff = now - timedelta(seconds=callback_timeout_seconds)
            cnt = 0
            for dlv in self._s["deliveries"].values():
                if dlv.status in {"AWAITING_CALLBACK", "RECONCILIATION_REQUIRED"} and dlv.last_attempt_at and dlv.last_attempt_at <= cutoff:
                    dlv.status = "DEAD_LETTER" if dlv.attempt_count >= dlv.max_attempts else "RETRY_PENDING"
                    dlv.next_attempt_at = None if dlv.status == "DEAD_LETTER" else now
                    cnt += 1
            return cnt

        def claim_due_deliveries(self, *, worker_id: str, now: datetime, batch_size: int, lease_seconds: int):
            claimed = []
            for dlv in list(self._s["deliveries"].values()):
                if len(claimed) >= batch_size:
                    break
                if dlv.status in {"PENDING", "RETRY_PENDING"} and (dlv.next_attempt_at is None or dlv.next_attempt_at <= now) and dlv.attempt_count < dlv.max_attempts:
                    outbox = self._s["outbox"][dlv.outbox_id]
                    dlv.status = "PROCESSING"
                    dlv.attempt_count += 1
                    dlv.last_attempt_at = now
                    dlv.next_attempt_at = None
                    dlv.lease_owner = worker_id
                    dlv.lease_expires_at = now + timedelta(seconds=lease_seconds)
                    att = NotificationDeliveryAttempt(
                        id=uuid.uuid4(),
                        delivery_id=dlv.delivery_id,
                        attempt_number=dlv.attempt_count,
                        started_at=now,
                        result_status="DISPATCHING",
                        created_at=now,
                    )
                    self._s["attempts"].setdefault(dlv.delivery_id, []).append(att)
                    claimed.append(
                        ClaimedDelivery(
                            delivery_id=dlv.delivery_id,
                            outbox_id=outbox.id,
                            attempt_number=dlv.attempt_count,
                            channel=dlv.channel,
                            recipient_alias=outbox.recipient_alias,
                            preferred_language=outbox.preferred_language,
                            template=outbox.template,
                            canonical_payload=dlv.canonical_payload,
                            payload_hash=dlv.payload_hash,
                            max_attempts=dlv.max_attempts,
                        )
                    )
            return claimed

        def lock_delivery_by_delivery_id(self, delivery_id: str):
            return self._s["deliveries"].get(delivery_id)

        def get_latest_attempt(self, delivery_id: str):
            items = self._s["attempts"].get(delivery_id) or []
            return items[-1] if items else None

    monkeypatch.setattr("backend.app.automation.dispatcher.NotificationRepository", _FakeRepo)


def _settings(**kwargs: Any) -> Settings:
    return Settings(
        _env_file=None,
        notifications_enabled=True,
        notification_dispatcher_enabled=True,
        n8n_base_url="http://n8n:5678",
        n8n_event_secret="evt-secret-test",
        n8n_callback_secret="cb-secret-test",
        n8n_webhook_header_name="X-Nyay-Webhook-Key",
        n8n_webhook_header_value="hdr-secret-test",
        **kwargs,
    )


def test_dispatcher_routes_exact_bytes_header_auth_and_race_preservation(monkeypatch: Any) -> None:
    now = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)
    cit_o, cit_dlv = _make_item(alias="citizen-demo", channel="email", locale="mr")
    sup_o, sup_dlv = _make_item(alias="supervisor-demo", channel="sms", locale="en", template="sla_warning")
    dep_o, dep_dlv = _make_item(alias="department-demo", channel="whatsapp", locale="hi", template="grievance_assigned")

    store = {
        "outbox": {cit_o.id: cit_o, sup_o.id: sup_o, dep_o.id: dep_o},
        "deliveries": {
            cit_dlv.delivery_id: cit_dlv,
            sup_dlv.delivery_id: sup_dlv,
            dep_dlv.delivery_id: dep_dlv,
        },
        "attempts": {},
    }
    _install_fake_repo(monkeypatch, store)
    sent_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Nyay-Webhook-Key") == "hdr-secret-test"
        body = json.loads(request.content.decode("utf-8"))
        verify(
            body["payload"].encode("utf-8"),
            int(body["timestamp"]),
            body["signature"],
            "evt-secret-test",
            int(now.timestamp()),
        )
        sent_requests.append((request.url.path, dict(request.headers), body))
        # Simulate F4 race: supervisor callback arrives and marks DELIVERED before HTTP returns
        if request.url.path == "/webhook/nyay-supervisor":
            sup_dlv.status = "DELIVERED"
            sup_dlv.delivered_at = now
        return httpx.Response(200, json={"accepted": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    dispatcher = NotificationDispatcher(
        lambda: _FakeDispatcherSession(store),  # type: ignore[return-value]
        settings=_settings(),
        http_client=client,
        clock=lambda: now,
        rng=lambda: 0.5,
    )
    summary = dispatcher.run_once()
    assert summary.claimed == 3
    assert summary.awaiting_callback == 2
    assert summary.delivered_via_race == 1
    assert {p for p, _, _ in sent_requests} == {
        "/webhook/nyay-citizen",
        "/webhook/nyay-supervisor",
        "/webhook/nyay-department",
    }
    # HTTP 200 without callback never auto-marks DELIVERED
    assert cit_dlv.status == "AWAITING_CALLBACK"
    assert dep_dlv.status == "AWAITING_CALLBACK"
    # Callback race winner stays DELIVERED
    assert sup_dlv.status == "DELIVERED"


def test_dispatcher_retries_timeout_429_5xx_4xx_lease_expiry_and_byte_preservation(monkeypatch: Any) -> None:
    t0 = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)
    clock = [t0]
    o1, dlv_429 = _make_item(channel="sms", max_attempts=3)
    o2, dlv_to = _make_item(channel="email", max_attempts=3)
    o3, dlv_4xx = _make_item(channel="whatsapp", max_attempts=3)
    _, dlv_lease = _make_item(
        channel="sms",
        status="PROCESSING",
        attempt_count=1,
        max_attempts=3,
        lease_owner="dead-worker",
        lease_expires_at=t0 - timedelta(seconds=10),
    )

    store = {
        "outbox": {o1.id: o1, o2.id: o2, o3.id: o3, dlv_lease.outbox_id: o1},
        "deliveries": {
            dlv_429.delivery_id: dlv_429,
            dlv_to.delivery_id: dlv_to,
            dlv_4xx.delivery_id: dlv_4xx,
            dlv_lease.delivery_id: dlv_lease,
        },
        "attempts": {},
    }
    _install_fake_repo(monkeypatch, store)
    payloads_by_dlv: dict[str, list[str]] = {}
    timestamps_by_dlv: dict[str, list[int]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        inner = json.loads(body["payload"])
        did = inner["delivery_id"]
        payloads_by_dlv.setdefault(did, []).append(body["payload"])
        timestamps_by_dlv.setdefault(did, []).append(int(body["timestamp"]))
        if did == dlv_to.delivery_id:
            raise httpx.ReadTimeout("timed out after connect")
        if did == dlv_4xx.delivery_id:
            return httpx.Response(401, json={"error": "bad auth"})
        return httpx.Response(429, json={"error": "rate limit"})

    dispatcher = NotificationDispatcher(
        lambda: _FakeDispatcherSession(store),  # type: ignore[return-value]
        settings=_settings(notification_retry_base_seconds=30, notification_retry_max_seconds=300),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: clock[0],
        rng=lambda: 0.5,
    )

    s1 = dispatcher.run_once()
    assert s1.recovered_leases == 1
    assert s1.reconciliation_required == 1
    assert s1.failed_config == 1
    assert s1.retried == 2
    assert dlv_to.status == "RECONCILIATION_REQUIRED"
    assert dlv_4xx.status == "FAILED"
    assert dlv_429.status == "RETRY_PENDING"
    assert dlv_lease.status == "RETRY_PENDING"

    # Advance clock past backoff & callback timeout -> reconciler + retry preserves identical payload bytes with fresh timestamp
    clock[0] = t0 + timedelta(seconds=120)
    s2 = dispatcher.run_once()
    assert s2.reconciled_timeouts == 1
    assert s2.claimed >= 3
    # Same exact canonical bytes emitted across retry attempts, new timestamp/signature!
    assert len(payloads_by_dlv[dlv_429.delivery_id]) == 2
    assert payloads_by_dlv[dlv_429.delivery_id][0] == payloads_by_dlv[dlv_429.delivery_id][1]
    assert timestamps_by_dlv[dlv_429.delivery_id][1] > timestamps_by_dlv[dlv_429.delivery_id][0]

    # Advance clock until max_attempts=3 exhausted -> DEAD_LETTER
    clock[0] = t0 + timedelta(seconds=400)
    s3 = dispatcher.run_once()
    assert s3.dead_lettered >= 1
    assert dlv_429.status == "DEAD_LETTER"


def test_dispatcher_per_item_lease_renewal_and_stale_worker_fencing(monkeypatch: Any) -> None:
    t0 = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)
    clock = [t0]
    o1, dlv1 = _make_item(channel="email", max_attempts=3)
    o2, dlv2 = _make_item(channel="sms", max_attempts=3)
    store = {
        "outbox": {o1.id: o1, o2.id: o2},
        "deliveries": {dlv1.delivery_id: dlv1, dlv2.delivery_id: dlv2},
        "attempts": {},
    }
    _install_fake_repo(monkeypatch, store)
    seen_lease_expiries: list[datetime | None] = []
    dispatched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inner = json.loads(json.loads(request.content.decode("utf-8"))["payload"])
        did = inner["delivery_id"]
        dispatched.append(did)
        seen_lease_expiries.append(store["deliveries"][did].lease_expires_at)
        # Advance clock while dispatching item 1
        clock[0] = clock[0] + timedelta(seconds=10)
        return httpx.Response(200, json={"accepted": True})

    dispatcher_a = NotificationDispatcher(
        lambda: _FakeDispatcherSession(store),  # type: ignore[return-value]
        settings=_settings(notification_lease_seconds=20),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        worker_id="worker-a",
        clock=lambda: clock[0],
        rng=lambda: 0.5,
    )
    summary = dispatcher_a.run_once()
    assert summary.claimed == 2
    assert summary.awaiting_callback == 2
    assert len(dispatched) == 2
    # Item 2 lease was renewed before dispatch at t0+10 -> expires at t0+30 > t0+20
    assert seen_lease_expiries[1] == t0 + timedelta(seconds=30)

    # Simulate stale Worker A after Worker B recovered expired lease & started Attempt 2
    o3, dlv3 = _make_item(channel="whatsapp", max_attempts=3)
    store["outbox"][o3.id] = o3
    store["deliveries"][dlv3.delivery_id] = dlv3
    dlv3.status = "PROCESSING"
    dlv3.attempt_count = 2
    dlv3.lease_owner = "worker-b"
    dlv3.lease_expires_at = t0 + timedelta(seconds=60)
    att2 = NotificationDeliveryAttempt(
        id=uuid.uuid4(),
        delivery_id=dlv3.delivery_id,
        attempt_number=2,
        started_at=t0 + timedelta(seconds=40),
        result_status="DISPATCHING",
        created_at=t0 + timedelta(seconds=40),
    )
    store["attempts"][dlv3.delivery_id] = [att2]

    from backend.app.repositories.notification import ClaimedDelivery

    stale_item = ClaimedDelivery(
        delivery_id=dlv3.delivery_id,
        outbox_id=o3.id,
        attempt_number=1,
        channel="whatsapp",
        recipient_alias="citizen-demo",
        preferred_language="mr",
        template="grievance_registered",
        canonical_payload=dlv3.canonical_payload,
        payload_hash=dlv3.payload_hash,
        max_attempts=3,
    )
    assert dispatcher_a._verify_and_renew_item_lease(stale_item) == "SKIP_STALE"
    assert dispatcher_a._finalize_item(stale_item, "AWAITING_CALLBACK", 200, None) is None
    assert dlv3.status == "PROCESSING"
    assert dlv3.lease_owner == "worker-b"
    assert att2.result_status == "DISPATCHING"
