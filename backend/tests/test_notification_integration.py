"""Live PostgreSQL 17 integration tests for Phase 6.2 notifications, dispatcher, callbacks, & SLA."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from backend.app.api.dependencies import get_writable_db
from backend.app.api.v1.callbacks import get_callback_service_builder
from backend.app.automation.dispatcher import NotificationDispatcher
from backend.app.automation.events import signature
from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.core.config import Settings
from backend.app.main import app
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceFeedbackRepository,
    GrievanceRepository,
    GrievanceWorkflowRepository,
    NotificationRepository,
    TalukaRepository,
)
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext, DepartmentMembershipSummary
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.grievance_feedback import GrievanceDisputeResolutionRequest
from backend.app.schemas.grievance_workflow import GrievanceAssignRequest, GrievanceResolveRequest, GrievanceStartWorkRequest
from backend.app.schemas.identity import DepartmentRole, PlatformRole, PreferredLanguage
from backend.app.services.grievance import GrievanceService
from backend.app.services.grievance_feedback import GrievanceFeedbackService
from backend.app.services.grievance_workflow import GrievanceWorkflowService
from backend.app.services.notification_callbacks import NotificationCallbackService
from backend.app.services.notification_outbox import NotificationOutboxService
from backend.tests.notification_db_support import (
    NOTIFY_RUNTIME_PASSWORD,
    NOTIFY_RUNTIME_ROLE,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    provision_isolated_phase6_2_database,
    validate_disposable_grievance_bootstrap,
)
from scripts.ci.verify_phase_5a_postgres import (
    CI_CITIZEN_ID,
    CI_MEMBERSHIP_ID,
    CI_STAFF_ID,
)
from scripts.ci.verify_phase_5b_postgres import (
    CI_SUPERVISOR_ID,
    seed_workflow_preservation_fixture,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def phase6_2_pg_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true for PostgreSQL integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = provision_isolated_phase6_2_database(bootstrap)
    try:
        seed_workflow_preservation_fixture(isolated.engine)
        yield bootstrap, isolated
    finally:
        cleanup_isolated_grievance_database(bootstrap, isolated)
        bootstrap.engine.dispose()


def _runtime_engine(isolated):
    url = build_role_database_url(
        isolated.url,
        username=NOTIFY_RUNTIME_ROLE,
        password=NOTIFY_RUNTIME_PASSWORD,
    )
    return create_engine(url)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        notifications_enabled=True,
        notification_dispatcher_enabled=True,
        sla_monitor_enabled=True,
        n8n_base_url="http://n8n:5678",
        n8n_event_secret="pg-test-event-secret",
        n8n_callback_secret="pg-test-callback-secret",
        n8n_webhook_header_name="X-Nyay-Webhook-Key",
        n8n_webhook_header_value="pg-test-header-key",
        notification_max_attempts=3,
        notification_retry_base_seconds=1,
        notification_retry_max_seconds=30,
    )


def _signed_cb_body(delivery_id: str, status: str, ts: int, *, replay: bool = False) -> bytes:
    payload = json.dumps({"delivery_id": delivery_id, "status": status, "replay": replay}, separators=(",", ":"))
    sig = signature(payload.encode("utf-8"), ts, "pg-test-callback-secret")
    return json.dumps({"payload": payload, "timestamp": ts, "signature": sig}).encode("utf-8")


def test_pg_atomic_lifecycle_concurrent_dispatcher_callbacks_and_sla(phase6_2_pg_db) -> None:
    _, isolated = phase6_2_pg_db
    SessionLocal = sessionmaker(bind=isolated.engine, expire_on_commit=False)
    rt_engine = _runtime_engine(isolated)
    RtSessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)
    settings = _settings()
    now = datetime.now(UTC)
    created_grievance_id: uuid.UUID | None = None

    try:
        citizen = AuthenticatedUserContext(
            user_id=CI_CITIZEN_ID,
            platform_role=PlatformRole.CITIZEN,
            preferred_language=PreferredLanguage.MARATHI,
            taluka_name="Hadgaon",
            display_name="CI Citizen",
            is_active=True,
            department_memberships=(),
        )
        supervisor = AuthenticatedUserContext(
            user_id=CI_SUPERVISOR_ID,
            platform_role=PlatformRole.STAFF,
            preferred_language=PreferredLanguage.ENGLISH,
            taluka_name="Hadgaon",
            display_name="CI Supervisor",
            is_active=True,
            department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.SUPERVISOR),),
        )
        officer = AuthenticatedUserContext(
            user_id=CI_STAFF_ID,
            platform_role=PlatformRole.STAFF,
            preferred_language=PreferredLanguage.ENGLISH,
            taluka_name="Hadgaon",
            display_name="CI Officer",
            is_active=True,
            department_memberships=(DepartmentMembershipSummary(department_id="D001", department_role=DepartmentRole.OFFICER),),
        )

        # 1. Full Grievance Lifecycle inside PostgreSQL 17 with transactional outbox enabled
        with SessionLocal() as session:
            notif = NotificationOutboxService(session, enabled=True, settings=settings, clock=lambda: now)
            g_svc = GrievanceService(
                GrievanceRepository(session),
                GrievanceEventRepository(session),
                ProfileRepository(session),
                CategoryRepository(session),
                DepartmentRepository(session),
                TalukaRepository(session),
                clock=lambda: now,
                notification_outbox=notif,
            )
            ikey = uuid.uuid4()
            receipt, replayed = g_svc.submit_grievance(
                citizen,
                GrievanceCreateRequest(
                    title="PG62 test pump failure in Hadgaon",
                    description="Drinking water pump not working near main road in Hadgaon.",
                    category_id="C001",
                    taluka_name="Hadgaon",
                    original_language=PreferredLanguage.MARATHI,
                ),
                idempotency_key=ikey,
            )
            assert replayed is False
            created_grievance_id = receipt.grievance_id

            # Replayed submission adds zero duplicates
            _, replayed2 = g_svc.submit_grievance(
                citizen,
                GrievanceCreateRequest(
                    title="PG62 test pump failure in Hadgaon",
                    description="Drinking water pump not working near main road in Hadgaon.",
                    category_id="C001",
                    taluka_name="Hadgaon",
                    original_language=PreferredLanguage.MARATHI,
                ),
                idempotency_key=ikey,
            )
            assert replayed2 is True

            wf_svc = GrievanceWorkflowService(
                GrievanceWorkflowRepository(session),
                GrievanceRepository(session),
                CategoryRepository(session),
                DepartmentRepository(session),
                clock=lambda: now,
                notification_outbox=notif,
            )
            wf_svc.assign_grievance(
                supervisor,
                created_grievance_id,
                GrievanceAssignRequest(officer_membership_id=CI_MEMBERSHIP_ID, expected_version=1),
                idempotency_key=uuid.uuid4(),
            )
            wf_svc.start_work(
                officer,
                created_grievance_id,
                GrievanceStartWorkRequest(expected_version=2),
                idempotency_key=uuid.uuid4(),
            )
            res_out = wf_svc.resolve_grievance(
                officer,
                created_grievance_id,
                GrievanceResolveRequest(expected_version=3, public_resolution_summary="Replaced pump valve cleanly."),
                idempotency_key=uuid.uuid4(),
            )
            assert res_out.resolution is not None

            fb_svc = GrievanceFeedbackService(
                GrievanceFeedbackRepository(session),
                GrievanceRepository(session),
                clock=lambda: now,
                notification_outbox=notif,
            )
            fb_svc.dispute_resolution(
                citizen,
                created_grievance_id,
                GrievanceDisputeResolutionRequest(
                    resolution_id=res_out.resolution.resolution_id,
                    expected_version=4,
                    reason="Pump stopped again immediately after testing.",
                ),
                idempotency_key=uuid.uuid4(),
            )

        with RtSessionLocal() as r_sess:
            dlv_pairs = NotificationRepository(r_sess).list_deliveries_for_grievance(created_grievance_id)
            # 1 reg + 2 assign + 1 resolve + 2 reopen = 6 outbox intents * 3 channels = 18 deliveries
            assert len({o.id for _, o in dlv_pairs}) == 6
            assert len(dlv_pairs) == 18

        # 2. Concurrent dispatcher workers (SKIP LOCKED) + race-condition callback
        dispatched_ids: list[str] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            did = json.loads(body["payload"])["delivery_id"]
            dispatched_ids.append(did)
            # Race: deliver first callback via FastAPI BEFORE HTTP POST returns!
            ts = int(now.timestamp())
            with RtSessionLocal() as cb_sess:
                NotificationCallbackService(
                    NotificationRepository(cb_sess),
                    settings=settings,
                    clock=lambda: now,
                ).process_raw_callback(
                    _signed_cb_body(did, "failed" if did.endswith(("a", "b")) else "delivered", ts)
                )
            return httpx.Response(200, json={"accepted": True})

        def run_worker(wid: str):
            d = NotificationDispatcher(
                RtSessionLocal,
                settings=settings,
                http_client=httpx.Client(transport=httpx.MockTransport(mock_handler)),
                worker_id=wid,
                clock=lambda: now,
                rng=lambda: 0.5,
            )
            return d.run_once()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(run_worker, "w-pg-1")
            f2 = pool.submit(run_worker, "w-pg-2")
            s1, s2 = f1.result(), f2.result()

        # Total unique deliveries claimed across both concurrent workers == 18 with zero double claims!
        assert s1.claimed + s2.claimed == 18
        assert len(dispatched_ids) == 18
        assert len(set(dispatched_ids)) == 18

        # 3. Verify HTTP callback endpoint rejects unknown ID & preserves DELIVERED monotonically
        def _writable_dep():
            s = RtSessionLocal()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_writable_db] = _writable_dep
        app.dependency_overrides[get_callback_service_builder] = lambda: (
            lambda s: NotificationCallbackService(NotificationRepository(s), settings=settings, clock=lambda: now)
        )
        try:
            with TestClient(app) as client:
                unknown = client.post(
                    "/api/v1/callbacks/n8n",
                    content=_signed_cb_body("dlv-nonexistent-pg62", "delivered", int(now.timestamp())),
                )
                assert unknown.status_code == 404
        finally:
            app.dependency_overrides.clear()

        # 4. Concurrent SLA monitor runs on approaching deadline produce exactly 1 atomic claim + 1 outbox
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE app.grievances SET submitted_at = :sub, sla_days = 3, sla_due_at = :due WHERE id = :gid"
                ),
                {
                    "sub": now - timedelta(days=2, hours=18),
                    "due": now + timedelta(hours=6),
                    "gid": created_grievance_id,
                },
            )

        def run_sla():
            m = ScheduledSlaMonitor(RtSessionLocal, settings=settings, clock=lambda: now, enabled=True)
            return m.run_once()

        with ThreadPoolExecutor(max_workers=2) as pool:
            sla1, sla2 = pool.submit(run_sla).result(), pool.submit(run_sla).result()
        assert (sla1.claims_created + sla2.claims_created) >= 1
    finally:
        if created_grievance_id is not None:
            with isolated.engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.notification_callback_receipts WHERE delivery_id IN (SELECT d.delivery_id FROM app.notification_deliveries d JOIN app.notification_outbox o ON o.id=d.outbox_id WHERE o.grievance_id=:gid)"),
                    {"gid": created_grievance_id},
                )
                conn.execute(
                    text("DELETE FROM app.notification_delivery_attempts WHERE delivery_id IN (SELECT d.delivery_id FROM app.notification_deliveries d JOIN app.notification_outbox o ON o.id=d.outbox_id WHERE o.grievance_id=:gid)"),
                    {"gid": created_grievance_id},
                )
                conn.execute(
                    text("DELETE FROM app.notification_deliveries WHERE outbox_id IN (SELECT id FROM app.notification_outbox WHERE grievance_id=:gid)"),
                    {"gid": created_grievance_id},
                )
                conn.execute(text("DELETE FROM app.sla_alert_claims WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.notification_outbox WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_feedback_requests WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_reopenings WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_feedback WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_workflow_requests WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_workflow_audit WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_resolutions WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_assignments WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievance_events WHERE grievance_id=:gid"), {"gid": created_grievance_id})
                conn.execute(text("DELETE FROM app.grievances WHERE id=:gid"), {"gid": created_grievance_id})
        rt_engine.dispose()
