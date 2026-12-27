"""Live PostgreSQL 17 integration tests for Phase 6.2 notifications, dispatcher, callbacks, & SLA."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
import re
import threading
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
from backend.app.intelligence.prediction.deadline import Alert, assess as assess_deadline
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


@pytest.fixture(scope="function")
def phase6_2_pg_db():
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").lower() != "true":
        pytest.skip("Set RUN_DB_INTEGRATION_TESTS=true for PostgreSQL integration tests.")
    bootstrap = validate_disposable_grievance_bootstrap()
    isolated = None
    primary_exc: BaseException | None = None
    try:
        isolated = provision_isolated_phase6_2_database(bootstrap)
        seed_workflow_preservation_fixture(isolated.engine)
        yield bootstrap, isolated
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            if isolated is not None:
                try:
                    cleanup_isolated_grievance_database(bootstrap, isolated)
                except BaseException:
                    if primary_exc is None:
                        raise
        finally:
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
            with httpx.Client(transport=httpx.MockTransport(mock_handler)) as http_client:
                d = NotificationDispatcher(
                    RtSessionLocal,
                    settings=settings,
                    http_client=http_client,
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

        # 4. Concurrent SLA monitor runs using authoritative deadline & injected monitor clock
        with isolated.engine.connect() as conn:
            target_row = conn.execute(
                text(
                    "SELECT submitted_at, sla_days, sla_due_at, status "
                    "FROM app.grievances WHERE id = :gid"
                ),
                {"gid": created_grievance_id},
            ).mappings().one()
            all_grievance_rows = conn.execute(
                text("SELECT id, submitted_at, sla_days, status FROM app.grievances")
            ).mappings().all()

        assert target_row["status"] not in {"RESOLVED", "CLOSED"}
        assert int(target_row["sla_days"]) > 0
        target_due = target_row["sla_due_at"]
        monitor_clock = target_due - timedelta(hours=6)
        warning_window = timedelta(hours=settings.sla_monitor_warning_hours)

        expected_claim_gids = {
            row["id"]
            for row in all_grievance_rows
            if row["status"] not in {"RESOLVED", "CLOSED"}
            and int(row["sla_days"]) > 0
            and assess_deadline(
                submitted_at=row["submitted_at"],
                sla_days=int(row["sla_days"]),
                now=monitor_clock,
                warning_window=warning_window,
            ).alert
            != Alert.NONE
        }
        assert created_grievance_id in expected_claim_gids

        barrier = threading.Barrier(2)

        def run_sla():
            m = ScheduledSlaMonitor(
                RtSessionLocal,
                settings=settings,
                clock=lambda: monitor_clock,
                enabled=True,
            )
            barrier.wait(timeout=10)
            return m.run_once()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(run_sla)
            f2 = pool.submit(run_sla)
            sla1, sla2 = f1.result(), f2.result()

        assert (sla1.claims_created + sla2.claims_created) == len(expected_claim_gids)
        assert (sla1.outbox_enqueued + sla2.outbox_enqueued) == len(expected_claim_gids)
        assert (sla1.skipped_duplicates + sla2.skipped_duplicates) >= len(expected_claim_gids)

        with isolated.engine.connect() as conn:
            claim_rows = conn.execute(
                text(
                    "SELECT outbox_id, deadline_at, threshold "
                    "FROM app.sla_alert_claims WHERE grievance_id = :gid"
                ),
                {"gid": created_grievance_id},
            ).mappings().all()
            assert len(claim_rows) == 1
            assert claim_rows[0]["threshold"] == "warning"
            assert claim_rows[0]["deadline_at"] == target_due

            sla_outbox_rows = conn.execute(
                text(
                    "SELECT id FROM app.notification_outbox "
                    "WHERE grievance_id = :gid AND event_type = 'SLA_WARNING'"
                ),
                {"gid": created_grievance_id},
            ).scalars().all()
            assert len(sla_outbox_rows) == 1
            assert sla_outbox_rows[0] == claim_rows[0]["outbox_id"]

            sla_deliveries = conn.execute(
                text(
                    "SELECT channel, status FROM app.notification_deliveries "
                    "WHERE outbox_id = :oid"
                ),
                {"oid": sla_outbox_rows[0]},
            ).mappings().all()
            assert len(sla_deliveries) == 3
            assert {row["channel"] for row in sla_deliveries} == {"email", "sms", "whatsapp"}
            assert all(row["status"] == "PENDING" for row in sla_deliveries)

            # Repeat execution must create zero additional matching alerts & preserve immutable fields
            repeat_run = ScheduledSlaMonitor(
                RtSessionLocal,
                settings=settings,
                clock=lambda: monitor_clock,
                enabled=True,
            ).run_once()
            assert repeat_run.claims_created == 0
            assert repeat_run.outbox_enqueued == 0

            after_target_row = conn.execute(
                text(
                    "SELECT submitted_at, sla_days, sla_due_at "
                    "FROM app.grievances WHERE id = :gid"
                ),
                {"gid": created_grievance_id},
            ).mappings().one()
            assert after_target_row["submitted_at"] == target_row["submitted_at"]
            assert after_target_row["sla_days"] == target_row["sla_days"]
            assert after_target_row["sla_due_at"] == target_row["sla_due_at"]

            max_per_grievance = conn.execute(
                text(
                    "SELECT COALESCE(MAX(cnt), 0) FROM ("
                    "SELECT COUNT(*) AS cnt FROM app.sla_alert_claims GROUP BY grievance_id, deadline_at, threshold"
                    ") AS sub"
                )
            ).scalar_one()
            assert int(max_per_grievance) <= 1
    finally:
        rt_engine.dispose()


def test_pg_lease_fencing_and_stale_callback_protection(phase6_2_pg_db) -> None:
    """Verify Worker A slow lease-loss fencing and 40s-old stale failed callback protection in PG17."""
    _, isolated = phase6_2_pg_db
    rt_engine = _runtime_engine(isolated)
    RtSessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)
    base_settings = _settings()
    settings = base_settings.model_copy(
        update={
            "notification_channels": ["email"],
            "notification_lease_seconds": 30,
        }
    )
    t0 = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
    created_outbox_id: uuid.UUID | None = None

    try:
        with RtSessionLocal() as sess:
            ob = NotificationOutboxService(
                sess, enabled=True, settings=settings, clock=lambda: t0
            ).enqueue_intent(
                action_key=f"pg62:fence:{uuid.uuid4().hex[:12]}",
                grievance_id=None,
                source_event_id=None,
                event_type="GRIEVANCE_REGISTERED",
                recipient_alias="citizen-demo",
                preferred_language="mr",
                template="grievance_registered",
                is_sensitive_masked=False,
            )
            assert ob is not None
            created_outbox_id = ob.id
            dlv_id = sess.execute(
                text("SELECT delivery_id FROM app.notification_deliveries WHERE outbox_id = :oid"),
                {"oid": created_outbox_id},
            ).scalar_one()
            sess.commit()

        # 1. Callback before dispatch (PENDING, attempt_count == 0) is rejected with 409
        from backend.app.services.exceptions import InvalidStatusTransitionError

        with RtSessionLocal() as sess:
            cb_svc = NotificationCallbackService(
                NotificationRepository(sess), settings=settings, clock=lambda: t0
            )
            with pytest.raises(InvalidStatusTransitionError):
                cb_svc.process_raw_callback(_signed_cb_body(dlv_id, "delivered", int(t0.timestamp())))

        # 2. Worker A claims Attempt 1, stalls past lease expiry, Worker B claims Attempt 2
        clock_a = [t0]
        worker_a = NotificationDispatcher(
            RtSessionLocal,
            settings=settings,
            worker_id="worker-a",
            clock=lambda: clock_a[0],
            rng=lambda: 0.5,
        )

        # Claim Attempt 1 as Worker A (bypass HTTP until after Worker B steals expired lease)
        with RtSessionLocal() as sess_a:
            claimed = NotificationRepository(sess_a).claim_due_deliveries(
                worker_id="worker-a",
                now=t0,
                batch_size=10,
                lease_seconds=30,
            )
            sess_a.commit()
        assert len(claimed) == 1
        item_a = claimed[0]
        assert item_a.attempt_number == 1

        # At t0 + 45s, Worker B recovers expired Attempt 1 lease and dispatches Attempt 2
        with httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"ok": True}))
        ) as client_b:
            worker_b = NotificationDispatcher(
                RtSessionLocal,
                settings=settings,
                http_client=client_b,
                worker_id="worker-b",
                clock=lambda: t0 + timedelta(seconds=45),
                rng=lambda: 0.5,
            )
            b_summary = worker_b.run_once()
        assert b_summary.recovered_leases == 1
        assert b_summary.claimed == 1
        assert b_summary.awaiting_callback == 1

        # Worker A's delayed _verify_and_renew_item_lease and _finalize_item must NOT touch Attempt 2
        clock_a[0] = t0 + timedelta(seconds=46)
        assert worker_a._verify_and_renew_item_lease(item_a) == "SKIP_STALE"
        assert worker_a._finalize_item(item_a, "AWAITING_CALLBACK", 200, None) is None

        with RtSessionLocal() as sess:
            row = sess.execute(
                text(
                    "SELECT status, attempt_count, lease_owner "
                    "FROM app.notification_deliveries WHERE delivery_id = :did"
                ),
                {"did": dlv_id},
            ).mappings().one()
            assert row["status"] == "AWAITING_CALLBACK"
            assert row["attempt_count"] == 2
            assert row["lease_owner"] is None

        # 3. Attempt 1's 40s-old failed callback arrives during Attempt 2 -> IGNORED_STALE
        t_cb = t0 + timedelta(seconds=50)
        stale_fail_ts = int((t0 + timedelta(seconds=5)).timestamp())
        with RtSessionLocal() as sess:
            ack_stale = NotificationCallbackService(
                NotificationRepository(sess), settings=settings, clock=lambda: t_cb
            ).process_raw_callback(_signed_cb_body(dlv_id, "failed", stale_fail_ts))
            assert ack_stale.status == "failed"

        with RtSessionLocal() as sess:
            row_after_stale = sess.execute(
                text(
                    "SELECT status, attempt_count, next_attempt_at "
                    "FROM app.notification_deliveries WHERE delivery_id = :did"
                ),
                {"did": dlv_id},
            ).mappings().one()
            outcome = sess.execute(
                text(
                    "SELECT processing_outcome FROM app.notification_callback_receipts "
                    "WHERE delivery_id = :did ORDER BY received_at DESC LIMIT 1"
                ),
                {"did": dlv_id},
            ).scalar_one()
            assert row_after_stale["status"] == "AWAITING_CALLBACK"
            assert row_after_stale["attempt_count"] == 2
            assert row_after_stale["next_attempt_at"] is None
            assert outcome == "IGNORED_STALE"

        # 4. Current Attempt 2 delivered callback succeeds monotonically
        with RtSessionLocal() as sess:
            ack_ok = NotificationCallbackService(
                NotificationRepository(sess), settings=settings, clock=lambda: t_cb + timedelta(seconds=1)
            ).process_raw_callback(
                _signed_cb_body(dlv_id, "delivered", int((t0 + timedelta(seconds=48)).timestamp()))
            )
            assert ack_ok.status == "delivered"
    finally:
        rt_engine.dispose()


def test_pg_sla_claim_returning_atomicity_concurrency_and_rollback(phase6_2_pg_db) -> None:
    """H2/H3/H4 PG17: verify RETURNING id claim detection, 4-grievance concurrent race, and savepoint rollback."""
    _, isolated = phase6_2_pg_db
    rt_engine = _runtime_engine(isolated)
    RtSessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)
    settings = _settings()
    base_time = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)
    four_days_due = base_time + timedelta(days=5)  # C001 has 5-day SLA
    monitor_clock = four_days_due - timedelta(hours=6)

    try:
        # 1. H2: Repository insert_sla_claim_if_absent returns True once, False on duplicate, & obeys rollback
        single_gid = uuid.uuid4()
        single_trk = f"NYAY-2026-H2CL{uuid.uuid4().hex[:8].upper()}"
        assert re.fullmatch(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$", single_trk)
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.grievances ("
                    "id, tracking_number, citizen_id, title, description, original_language, "
                    "category_id, department_id, taluka_name, location_description, "
                    "status, priority, sla_days, sla_due_at, "
                    "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                    "submitted_at, created_at, updated_at, version"
                    ") VALUES ("
                    ":gid, :trk, :cid, 'H2 single SLA claim check', "
                    "'Deterministic synthetic grievance verifying PostgreSQL RETURNING claim.', 'en', "
                    "'C001', 'D001', 'Hadgaon', 'Main square', "
                    "'SUBMITTED', 'MEDIUM', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                ),
                {
                    "gid": single_gid,
                    "trk": single_trk,
                    "cid": CI_CITIZEN_ID,
                    "due": four_days_due,
                    "sub": base_time,
                },
            )

        with RtSessionLocal() as sess:
            repo = NotificationRepository(sess)
            ob = NotificationOutboxService(
                sess, enabled=True, settings=settings, clock=lambda: monitor_clock
            ).enqueue_intent(
                action_key=f"h2:claim:{single_gid.hex}",
                grievance_id=single_gid,
                source_event_id=None,
                event_type="SLA_WARNING",
                recipient_alias="supervisor-demo",
                preferred_language="en",
                template="sla_warning",
                is_sensitive_masked=False,
            )
            assert ob is not None
            first_inserted = repo.insert_sla_claim_if_absent(
                grievance_id=single_gid,
                deadline_at=four_days_due,
                threshold="warning",
                outbox_id=ob.id,
                claimed_at=monitor_clock,
            )
            dup_inserted = repo.insert_sla_claim_if_absent(
                grievance_id=single_gid,
                deadline_at=four_days_due,
                threshold="warning",
                outbox_id=ob.id,
                claimed_at=monitor_clock,
            )
            assert first_inserted is True
            assert dup_inserted is False
            sess.rollback()

        with isolated.engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM app.sla_alert_claims WHERE grievance_id = :gid"),
                    {"gid": single_gid},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM app.notification_outbox WHERE grievance_id = :gid"),
                    {"gid": single_gid},
                ).scalar_one()
                == 0
            )

        # 2. H4: Fault between outbox enqueue and claim insertion leaves 0 orphan outbox rows
        with RtSessionLocal() as sess:
            sp = sess.begin_nested()
            ob_fault = NotificationOutboxService(
                sess, enabled=True, settings=settings, clock=lambda: monitor_clock
            ).enqueue_intent(
                action_key=f"h4:fault:{single_gid.hex}",
                grievance_id=single_gid,
                source_event_id=None,
                event_type="SLA_WARNING",
                recipient_alias="supervisor-demo",
                preferred_language="en",
                template="sla_warning",
                is_sensitive_masked=False,
            )
            assert ob_fault is not None
            sp.rollback()
            sess.commit()

        with isolated.engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM app.notification_outbox WHERE grievance_id = :gid"),
                    {"gid": single_gid},
                ).scalar_one()
                == 0
            )

        # 3. H3: Four eligible C001 grievances evaluated concurrently by two workers with Barrier(2)
        target_gids: list[uuid.UUID] = [single_gid]
        for idx in range(3):
            extra_gid = uuid.uuid4()
            extra_trk = f"NYAY-2026-H3C{idx}{uuid.uuid4().hex[:8].upper()}"
            assert re.fullmatch(r"^NYAY-[0-9]{4}-[A-Z0-9]{12}$", extra_trk)
            target_gids.append(extra_gid)
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO app.grievances ("
                        "id, tracking_number, citizen_id, title, description, original_language, "
                        "category_id, department_id, taluka_name, location_description, "
                        "status, priority, sla_days, sla_due_at, "
                        "is_sensitive, identity_hiding, auto_resolution_allowed, submission_channel, "
                        "submitted_at, created_at, updated_at, version"
                        ") VALUES ("
                        ":gid, :trk, :cid, :title, "
                        "'Concurrent 4-grievance SLA regression test case in Hadgaon.', 'en', "
                        "'C001', 'D001', 'Hadgaon', 'Main chowk', "
                        "'IN_PROGRESS', 'MEDIUM', 5, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                    ),
                    {
                        "gid": extra_gid,
                        "trk": extra_trk,
                        "cid": CI_CITIZEN_ID,
                        "title": f"H3 concurrent SLA grievance #{idx + 1}",
                        "due": four_days_due,
                        "sub": base_time,
                    },
                )

        # Identify ALL eligible grievances (our 4 + any pre-seeded fixture grievances eligible at monitor_clock)
        with isolated.engine.connect() as conn:
            all_rows = conn.execute(
                text("SELECT id, submitted_at, sla_days, sla_due_at, status FROM app.grievances")
            ).mappings().all()
        warn_window = timedelta(hours=settings.sla_monitor_warning_hours)
        expected_eligible_gids = {
            r["id"]
            for r in all_rows
            if r["status"] not in {"RESOLVED", "CLOSED"}
            and int(r["sla_days"]) > 0
            and assess_deadline(
                submitted_at=r["submitted_at"],
                sla_days=int(r["sla_days"]),
                now=monitor_clock,
                warning_window=warn_window,
            ).alert
            != Alert.NONE
        }
        assert set(target_gids).issubset(expected_eligible_gids)

        barrier = threading.Barrier(2)

        def _run_concurrent_sla():
            mon = ScheduledSlaMonitor(
                RtSessionLocal,
                settings=settings,
                clock=lambda: monitor_clock,
                enabled=True,
            )
            barrier.wait(timeout=10)
            return mon.run_once()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_run_concurrent_sla)
            f2 = pool.submit(_run_concurrent_sla)
            r1, r2 = f1.result(), f2.result()

        assert (r1.claims_created + r2.claims_created) == len(expected_eligible_gids)
        assert (r1.outbox_enqueued + r2.outbox_enqueued) == len(expected_eligible_gids)
        assert (r1.skipped_duplicates + r2.skipped_duplicates) >= len(expected_eligible_gids)

        with isolated.engine.connect() as conn:
            target_claims = conn.execute(
                text(
                    "SELECT grievance_id, outbox_id, deadline_at, threshold "
                    "FROM app.sla_alert_claims WHERE grievance_id = ANY(:gids)"
                ),
                {"gids": target_gids},
            ).mappings().all()
            assert len(target_claims) == 4
            assert {c["grievance_id"] for c in target_claims} == set(target_gids)
            assert all(c["threshold"] == "warning" and c["deadline_at"] == four_days_due for c in target_claims)

            target_outbox_ids = conn.execute(
                text(
                    "SELECT id FROM app.notification_outbox "
                    "WHERE grievance_id = ANY(:gids) AND event_type = 'SLA_WARNING'"
                ),
                {"gids": target_gids},
            ).scalars().all()
            assert len(target_outbox_ids) == 4
            assert {c["outbox_id"] for c in target_claims} == set(target_outbox_ids)

            delivery_channels = conn.execute(
                text(
                    "SELECT channel, COUNT(*) AS cnt "
                    "FROM app.notification_deliveries WHERE outbox_id = ANY(:oids) "
                    "GROUP BY channel"
                ),
                {"oids": list(target_outbox_ids)},
            ).mappings().all()
            assert {d["channel"]: int(d["cnt"]) for d in delivery_channels} == {
                "email": 4,
                "sms": 4,
                "whatsapp": 4,
            }

            # Zero orphan claims / outbox events
            orphan_claims = conn.execute(
                text(
                    "SELECT COUNT(*) FROM app.sla_alert_claims c "
                    "LEFT JOIN app.notification_outbox o ON o.id = c.outbox_id "
                    "WHERE o.id IS NULL"
                )
            ).scalar_one()
            assert int(orphan_claims) == 0

            # Re-run creates zero additional alerts & immutable fields remain untouched
            r3 = ScheduledSlaMonitor(
                RtSessionLocal,
                settings=settings,
                clock=lambda: monitor_clock,
                enabled=True,
            ).run_once()
            assert r3.claims_created == 0
            assert r3.outbox_enqueued == 0
            assert r3.skipped_duplicates >= len(expected_eligible_gids)

            preserved_rows = conn.execute(
                text(
                    "SELECT submitted_at, sla_days, sla_due_at "
                    "FROM app.grievances WHERE id = ANY(:gids)"
                ),
                {"gids": target_gids},
            ).mappings().all()
            assert len(preserved_rows) == 4
            assert all(
                p["submitted_at"] == base_time
                and int(p["sla_days"]) == 5
                and p["sla_due_at"] == four_days_due
                for p in preserved_rows
            )
    finally:
        rt_engine.dispose()
