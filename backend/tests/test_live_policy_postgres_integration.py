"""Isolated PostgreSQL 17 integration, concurrency & fault-injection tests for Extension 01."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import os
import threading
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.core.config import Settings
from backend.app.models.grievance import Grievance
from backend.app.models.live_policy import PolicyReconciliationDelivery
from backend.app.policies.live import EvidenceMode, GrievancePolicyChangedEvent
from backend.app.policies.live.loader import load_policy_snapshot_from_zip
from backend.app.repositories import (
    CategoryRepository,
    DepartmentRepository,
    GrievanceEventRepository,
    GrievanceRepository,
    TalukaRepository,
)
from backend.app.repositories.grievance import StaffGrievanceFilters
from backend.app.repositories.live_policy import LivePolicyRepository
from backend.app.repositories.notification import NotificationRepository
from backend.app.repositories.profile import ProfileRepository
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.grievance import GrievanceCreateRequest
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.schemas.live_policy import GrievanceAnswersPatchRequest
from backend.app.services.exceptions import (
    GrievanceVersionConflictError,
    PolicyConflictError,
    PolicyValidationError,
)
from backend.app.services.grievance import GrievanceService
from backend.app.services.live_policy import (
    DatabaseLivePolicyResolver,
    GrievancePolicyService,
    LivePolicyAdminService,
)
from backend.app.services.policy_reconciliation import (
    DEVEN_E03_CONSUMER,
    RAJ_E05_E07_CONSUMER,
    PolicyReconciliationRegistry,
    dispatch_pending_reconciliation_deliveries,
)
from scripts.verify_live_policy import _make_synthetic_zip, _synthetic_v2_v4_csvs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true",
        reason="PostgreSQL 17 integration tests require RUN_DB_INTEGRATION_TESTS=true",
    ),
]

_APPROVED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_EXPECTED_TEST_PORT = 54331
_EXPECTED_TEST_DB = "nyay_grievance_test"
_EXPECTED_TEST_USER = "nyay_grievance_test"
_EXPECTED_TEST_MARKER = "nyay_grievance_test_v1"


def _validated_disposable_engine():
    """Strictly verify isolated local PostgreSQL 17 test database before any mutation."""
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
        raise RuntimeError("TEST_DISPOSABLE_MUTATION=true is required for E01 PG17 tests.")
    raw_url = os.environ["TEST_DATABASE_URL"]
    parsed = urlsplit(raw_url)
    host = (parsed.hostname or "").casefold()
    db_name = parsed.path.lstrip("/")
    if host not in _APPROVED_LOOPBACK_HOSTS:
        raise RuntimeError(f"Refusing non-loopback host {host!r} for E01 PG17 integration tests.")
    if parsed.port != _EXPECTED_TEST_PORT:
        raise RuntimeError(f"TEST_DATABASE_URL port must be {_EXPECTED_TEST_PORT}, got {parsed.port!r}.")
    if db_name != _EXPECTED_TEST_DB or parsed.username != _EXPECTED_TEST_USER:
        raise RuntimeError("TEST_DATABASE_URL must target isolated nyay_grievance_test DB/user.")

    engine = create_engine(raw_url, pool_pre_ping=True)
    with engine.connect() as conn:
        cur_db, cur_user, ver_num = conn.execute(
            text(
                "SELECT pg_catalog.current_database(), pg_catalog.current_user, "
                "pg_catalog.current_setting('server_version_num')::integer"
            )
        ).one()
        if cur_db != _EXPECTED_TEST_DB or cur_user != _EXPECTED_TEST_USER:
            engine.dispose()
            raise RuntimeError(f"Connected DB/user mismatch: {cur_db!r}/{cur_user!r}.")
        if ver_num < 170000 or ver_num >= 180000:
            engine.dispose()
            raise RuntimeError(f"Expected PostgreSQL 17, got server_version_num={ver_num}.")
        marker = conn.execute(
            text(
                "SELECT marker FROM app.test_environment_marker "
                "WHERE marker = :m LIMIT 1"
            ),
            {"m": _EXPECTED_TEST_MARKER},
        ).scalar_one_or_none()
        if marker != _EXPECTED_TEST_MARKER:
            engine.dispose()
            raise RuntimeError(f"Missing required disposable DB marker {_EXPECTED_TEST_MARKER!r}.")
    return engine


def _build_local_packs():
    packs = _synthetic_v2_v4_csvs()
    packs["V3"]["local_rules.csv"] = (
        "category_id,taluka,department_id,sla_days,require_review\n"
        "C001,Ardhapur,D001,1,False\n"
    )
    packs["V4"]["local_rules.csv"] = (
        "category_id,taluka,department_id,sla_days,require_review\n"
        "C001,Mudkhed,D001,2,True\n"
    )
    return packs


def _reset_live_policy_tables_for_isolated_test(engine) -> None:
    """Reset mutable E01 version/reconciliation state cleanly between tests in disposable CI DB."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM app.policy_reconciliation_deliveries"))
        conn.execute(text("DELETE FROM app.grievance_field_answers"))
        conn.execute(text("DELETE FROM app.grievance_effective_policies"))
        # Note: append-only history & activation_events stay preserved; only deactivate policy_versions rows
        # and give each test unique version transitions or fresh disposable grievances.


def _seed_user(session, *, role: str, taluka: str = "Nanded") -> UUID:
    uid = uuid4()
    session.execute(
        text("INSERT INTO auth.users (id, email) VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"),
        {"id": uid, "email": f"{role.lower()}-{uid.hex[:8]}@example.invalid"},
    )
    session.execute(
        text(
            "INSERT INTO app.profiles (id, platform_role, display_name, preferred_language, taluka_name, is_active) "
            "VALUES (:id, :role, :name, 'en', :taluka, true) "
            "ON CONFLICT (id) DO UPDATE SET platform_role = EXCLUDED.platform_role, is_active = true, taluka_name = EXCLUDED.taluka_name"
        ),
        {"id": uid, "role": role, "name": f"Test {role}", "taluka": taluka},
    )
    session.flush()
    return uid


def _make_grievance_service(session, *, clock):
    return GrievanceService(
        GrievanceRepository(session),
        GrievanceEventRepository(session),
        ProfileRepository(session),
        CategoryRepository(session),
        DepartmentRepository(session),
        TalukaRepository(session),
        clock=clock,
        live_policy_repository=LivePolicyRepository(session),
    )


def _insert_v1_grievance(session, *, citizen_id: UUID, status: str = "SUBMITTED", submitted_at: datetime) -> UUID:
    gid = uuid4()
    sla_due_at = submitted_at + timedelta(days=5)
    trk = f"NYAY-2026-E01{gid.hex[:9].upper()}"
    session.execute(
        text(
            """
            INSERT INTO app.grievances (
                id, tracking_number, citizen_id, title, description, original_language,
                category_id, department_id, taluka_name, status, priority, sla_days,
                sla_due_at, is_sensitive, identity_hiding, auto_resolution_allowed,
                submission_channel, submitted_at
            ) VALUES (
                :id, :trk, :cid, 'Pothole near bus stand', 'Large pothole near main bus stand causing hazard.',
                'en', 'C001', 'D001', 'Nanded', :status, 'HIGH', 5, :due, false, false, true, 'WEB', :sub
            )
            """
        ),
        {
            "id": gid,
            "trk": trk,
            "cid": citizen_id,
            "status": status,
            "due": sla_due_at,
            "sub": submitted_at,
        },
    )
    session.flush()
    return gid


# ---------------------------------------------------------------------------
# TEST 1: Full V1 -> V2 -> invalid V3 -> V3 -> V4 lifecycle, FIX-05 & append-only triggers
# ---------------------------------------------------------------------------


def test_pg_01_v1_to_v4_lifecycle_effective_deadlines_and_append_only_triggers():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    try:
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN")
            open_gid = _insert_v1_grievance(session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt)
            closed_gid = _insert_v1_grievance(session, citizen_id=citizen_id, status="CLOSED", submitted_at=sub_dt)
            session.commit()

        # Verify V1 active initially
        with SessionLocal() as session:
            v1_active = DatabaseLivePolicyResolver(session).get_active_policy()
            assert v1_active.policy_version == "V1"
            v1_rev = v1_active.policy_revision

        # Preview V2 (must not mutate)
        v2_zip = _make_synthetic_zip("V2", packs["V2"])
        with SessionLocal() as session:
            prev = LivePolicyAdminService(session).preview_archive(zip_bytes=v2_zip, requested_version="V2")
            assert prev.valid and prev.snapshot_fingerprint is not None
            v2_fp = prev.snapshot_fingerprint
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V1"

        # Stale revision & fingerprint mismatch -> 409
        v2_load = load_policy_snapshot_from_zip(v2_zip, requested_version="V2")
        with SessionLocal() as session:
            svc = LivePolicyAdminService(session)
            with pytest.raises(PolicyConflictError):
                svc.activate_snapshot(
                    load_result=v2_load,
                    actor_user_id=admin_id,
                    expected_policy_revision="stale-rev",
                    expected_snapshot_fingerprint=v2_fp,
                )
            with pytest.raises(PolicyConflictError):
                svc.activate_snapshot(
                    load_result=v2_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=v1_rev,
                    expected_snapshot_fingerprint="0" * 64,
                )
            session.rollback()

        # Activate V2 atomically
        with SessionLocal() as session:
            act_v2, _ = LivePolicyAdminService(session).activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=v1_rev,
                expected_snapshot_fingerprint=v2_fp,
            )
            session.commit()
        assert act_v2.active_version == "V2" and not act_v2.idempotent_replay

        # Verify open case rerouted D001->D021, original 5d snapshot preserved, CLOSED untouched
        with SessionLocal() as session:
            g_open = session.get(Grievance, open_gid)
            g_closed = session.get(Grievance, closed_gid)
            assert g_open is not None and g_closed is not None
            assert g_open.department_id == "D021"
            assert g_open.sla_days == 5 and g_open.sla_due_at == sub_dt + timedelta(days=5)
            assert g_closed.department_id == "D001"
            proj = GrievanceRepository(session).get_for_staff_departments(frozenset({"D021"}), open_gid)
            assert proj is not None
            assert proj.resolved_sla_days == 4
            assert proj.resolved_sla_due_at == sub_dt + timedelta(days=4)
            # D001 staff can NO LONGER see the rerouted case!
            assert GrievanceRepository(session).get_for_staff_departments(frozenset({"D001"}), open_gid) is None

        # Repeat V2 activation -> idempotent replay, zero duplicate events
        with SessionLocal() as session:
            replay, replay_evs = LivePolicyAdminService(session).activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v2.policy_revision,
                expected_snapshot_fingerprint=v2_fp,
            )
            session.commit()
            assert replay.idempotent_replay is True and replay_evs == []

        # Invalid V3 leaves V2 active
        bad_v3 = dict(packs["V3"])
        bad_v3["grievance_category_master.csv"] = bad_v3["grievance_category_master.csv"].replace("D021", "D999", 1)
        bad_load = load_policy_snapshot_from_zip(_make_synthetic_zip("V3", bad_v3), requested_version="V3")
        with SessionLocal() as session:
            with pytest.raises(PolicyValidationError):
                LivePolicyAdminService(session).activate_snapshot(
                    load_result=bad_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=act_v2.policy_revision,
                    expected_snapshot_fingerprint="a" * 64,
                )
            session.rollback()
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V2"

        # Patch V2 answer (landmark) + optimistic concurrency 409 check
        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with SessionLocal() as session:
            cur_ver = session.get(Grievance, open_gid).version  # type: ignore[union-attr]
            with pytest.raises(GrievanceVersionConflictError):
                GrievancePolicyService(session).patch_grievance_answers(
                    citizen_ctx,
                    open_gid,
                    GrievanceAnswersPatchRequest(expected_version=cur_ver + 5, answers={"landmark": "Bus Stand"}),
                )
            with pytest.raises(PolicyValidationError):
                GrievancePolicyService(session).patch_grievance_answers(
                    citizen_ctx,
                    open_gid,
                    GrievanceAnswersPatchRequest(
                        policy_revision=act_v2.policy_revision,
                        expected_version=cur_ver,
                        answers={"unknown_injected_field": "nope"},
                    ),
                )
            patched = GrievancePolicyService(session).patch_grievance_answers(
                citizen_ctx,
                open_gid,
                GrievanceAnswersPatchRequest(
                    policy_revision=act_v2.policy_revision,
                    expected_version=cur_ver,
                    answers={"landmark": "Bus Stand"},
                ),
            )
            session.commit()
            assert patched.requires_follow_up is False

        # Activate V3 -> verify effective deadline 2026-12-31 AND staff overdue queue + SLA monitor (FIX-05)!
        v3_load = load_policy_snapshot_from_zip(_make_synthetic_zip("V3", packs["V3"]), requested_version="V3")
        assert v3_load.valid and v3_load.snapshot is not None
        with SessionLocal() as session:
            act_v3, _ = LivePolicyAdminService(session).activate_snapshot(
                load_result=v3_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v2.policy_revision,
                expected_snapshot_fingerprint=v3_load.snapshot.snapshot_fingerprint,
            )
            session.commit()

        # Check at 2027-01-01 (overdue under V3 2d=2026-12-31, NOT overdue under original V1 5d=2027-01-03!)
        eval_clock = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
        with SessionLocal() as session:
            overdue_page = GrievanceRepository(session).list_for_staff_departments(
                frozenset({"D021"}),
                filters=StaffGrievanceFilters(overdue=True),
                now=eval_clock,
            )
            assert any(item.id == open_gid for item in overdue_page.items)
            sla_cands = NotificationRepository(session).list_active_grievances_for_sla(limit=100)
            matched_cand = next(c for c in sla_cands if c.grievance_id == open_gid)
            assert matched_cand.sla_days == 2
            assert matched_cand.sla_due_at == sub_dt + timedelta(days=2)

        # Activate V4 -> verify 3d deadline (2027-01-01), evidence before_after, escalation 12|6
        v4_load = load_policy_snapshot_from_zip(_make_synthetic_zip("V4", packs["V4"]), requested_version="V4")
        assert v4_load.valid and v4_load.snapshot is not None
        with SessionLocal() as session:
            act_v4, _ = LivePolicyAdminService(session).activate_snapshot(
                load_result=v4_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v3.policy_revision,
                expected_snapshot_fingerprint=v4_load.snapshot.snapshot_fingerprint,
            )
            session.commit()

        with SessionLocal() as session:
            eff_v4 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(grievance_id=open_gid)
            assert eff_v4.policy_version == "V4"
            assert eff_v4.effective_sla_days == 3
            assert eff_v4.effective_deadline == sub_dt + timedelta(days=3)
            assert eff_v4.original_deadline == sub_dt + timedelta(days=5)
            assert eff_v4.evidence_mode is EvidenceMode.BEFORE_AFTER
            assert eff_v4.escalation_hours_str == "12|6"
            assert eff_v4.missing_fields == ("access_blocked", "days_seen")

            # Append-only triggers reject DELETE on audit & history tables
            with pytest.raises(DBAPIError):
                session.execute(text("DELETE FROM app.policy_activation_events"))
            session.rollback()
            with pytest.raises(DBAPIError):
                session.execute(text("DELETE FROM app.grievance_policy_history"))
            session.rollback()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# TEST 2: FIX-03 Local rule submission receipt & DB consistency under active V4
# ---------------------------------------------------------------------------


def test_pg_02_fix03_local_rule_submission_receipt_matches_persisted_row():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    now = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)

    try:
        with SessionLocal() as session:
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Mudkhed")
            session.commit()

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Mudkhed",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with SessionLocal() as session:
            active = DatabaseLivePolicyResolver(session).get_active_policy()
            assert active.policy_version == "V4"
            svc = _make_grievance_service(session, clock=lambda: now)
            req = GrievanceCreateRequest(
                title="Road pothole in Mudkhed",
                description="Large road pothole causing traffic hazard near Mudkhed market.",
                category_id="C001",
                taluka_name="Mudkhed",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision=active.policy_revision,
                answers={"landmark": "Market Gate", "access_blocked": False, "days_seen": 3},
            )
            ikey = uuid4()
            receipt, replayed = svc.submit_grievance(citizen_ctx, req, idempotency_key=ikey)
            assert replayed is False
            # V4 C001 Mudkhed local rule: D001, 2 days, require_review=True -> auto_resolution_allowed=False
            assert receipt.department_id == "D001"
            assert receipt.department_name == "Public Works Department"
            assert receipt.sla_days == 2
            assert receipt.sla_due_at == now + timedelta(days=2)
            assert receipt.auto_resolution_allowed is False

            # Replay returns identical receipt
            replay_r, was_replayed = svc.submit_grievance(citizen_ctx, req, idempotency_key=ikey)
            assert was_replayed is True
            assert replay_r == receipt
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# TEST 3: FIX-04 Stale policy revision, unknown keys, and urgent protected submission
# ---------------------------------------------------------------------------


def test_pg_03_fix04_stale_revision_unknown_keys_and_urgent_protected_intake():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    now = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)

    try:
        with SessionLocal() as session:
            citizen_id = _seed_user(session, role="CITIZEN")
            session.commit()

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with SessionLocal() as session:
            active = DatabaseLivePolicyResolver(session).get_active_policy()
            svc = _make_grievance_service(session, clock=lambda: now)

            # 1. Stale revision rejected 409 without consuming idempotency key
            ikey = uuid4()
            stale_req = GrievanceCreateRequest(
                title="Pothole near station",
                description="Deep pothole near Nanded railway station road.",
                category_id="C001",
                taluka_name="Nanded",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision="v2-obsolete-rev",
                answers={"landmark": "Station", "access_blocked": False, "days_seen": 2},
            )
            with pytest.raises(PolicyConflictError) as exc_stale:
                svc.submit_grievance(citizen_ctx, stale_req, idempotency_key=ikey)
            assert exc_stale.value.error_code == "POLICY_REVISION_STALE"
            session.rollback()

            # Retrying same key with current revision succeeds
            fresh_req = stale_req.model_copy(update={"policy_revision": active.policy_revision})
            receipt, _ = svc.submit_grievance(citizen_ctx, fresh_req, idempotency_key=ikey)
            assert receipt.department_id == "D021" and receipt.sla_days == 3

            # 2. Unknown answer key -> 422 INVALID_DYNAMIC_ANSWERS
            bad_ans_req = fresh_req.model_copy(
                update={"answers": {"landmark": "Station", "access_blocked": False, "days_seen": 2, "evil_key": 1}}
            )
            with pytest.raises(PolicyValidationError) as exc_bad:
                svc.submit_grievance(citizen_ctx, bad_ans_req, idempotency_key=uuid4())
            assert exc_bad.value.error_code == "INVALID_DYNAMIC_ANSWERS"
            session.rollback()

            # 3. Protected C017 with missing answers -> recorded immediately!
            c017_req = GrievanceCreateRequest(
                title="Urgent safety concern",
                description="Immediate safety concern requiring urgent human intervention.",
                category_id="C017",
                taluka_name="Nanded",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision=active.policy_revision,
                answers={},
            )
            r_c017, _ = svc.submit_grievance(citizen_ctx, c017_req, idempotency_key=uuid4())
            assert r_c017.is_sensitive is True
            assert r_c017.auto_resolution_allowed is False
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# TEST 4: FIX-06 Durable reconciliation deliveries, consumer failure, recovery & rollback
# ---------------------------------------------------------------------------


def test_pg_04_fix06_durable_reconciliation_deliveries_failure_and_recovery():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    @contextmanager
    def _open_tx():
        s = SessionLocal()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    try:
        # 1. Confirm previously activated events created durable AWAITING_CONSUMER deliveries (unregistered consumers!)
        empty_registry = PolicyReconciliationRegistry()
        summary_unreg = dispatch_pending_reconciliation_deliveries(_open_tx, empty_registry)
        assert summary_unreg.scanned >= 1
        assert summary_unreg.awaiting_consumer == summary_unreg.scanned
        assert summary_unreg.completed == 0

        # 2. Register Deven (failing once!) and Raj (succeeding!) -> Raj completes, Deven stays PENDING for recovery
        deven_calls = {"n": 0}
        raj_events: list[GrievancePolicyChangedEvent] = []

        class _FlakyDeven:
            def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
                deven_calls["n"] += 1
                if deven_calls["n"] == 1:
                    raise RuntimeError("transient_e03_timeout")

        class _OkRaj:
            def on_grievance_policy_changed(self, event: GrievancePolicyChangedEvent) -> None:
                raj_events.append(event)

        reg = PolicyReconciliationRegistry()
        reg.register(DEVEN_E03_CONSUMER, _FlakyDeven())
        reg.register(RAJ_E05_E07_CONSUMER, _OkRaj())

        s1 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s1.completed >= 1  # Raj succeeded even though Deven threw!
        assert s1.retry_pending >= 1  # Deven preserved as PENDING (never dropped!)

        # 3. Recovery pass -> Deven now succeeds and completes cleanly; zero duplicate Raj calls!
        raj_count_before = len(raj_events)
        s2 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s2.completed >= 1
        assert s2.retry_pending == 0 and s2.failed == 0
        assert len(raj_events) == raj_count_before

        # 4. Third pass -> zero remaining work (idempotent!)
        s3 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s3.scanned == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# TEST 5: FIX-05 ScheduledSlaMonitor uses effective deadline from live policy
# ---------------------------------------------------------------------------


def test_pg_05_fix05_sla_monitor_evaluates_effective_deadline():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    # Use a clock past V4 3-day effective deadline (2027-01-01) so monitor creates SLA alerts
    now = datetime(2027, 1, 2, 0, 0, tzinfo=UTC)

    try:
        monitor = ScheduledSlaMonitor(
            SessionLocal,
            settings=Settings(_env_file=None, sla_monitor_enabled=True, notifications_enabled=True),
            clock=lambda: now,
            enabled=True,
        )
        run1 = monitor.run_once()
        assert run1.scanned >= 1
        assert run1.claims_created >= 1
        # Second run at same clock creates zero duplicate claims
        run2 = monitor.run_once()
        assert run2.claims_created == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# TEST 6: Concurrent submission serialization under shared policy advisory lock
# ---------------------------------------------------------------------------


def test_pg_06_concurrent_submissions_serialize_cleanly_under_policy_lock():
    engine = _validated_disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    now = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)

    try:
        with SessionLocal() as session:
            c1 = _seed_user(session, role="CITIZEN")
            c2 = _seed_user(session, role="CITIZEN")
            active_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision
            session.commit()

        barrier = threading.Barrier(2)
        results: list[UUID] = []
        errors: list[Exception] = []

        def _worker(cid: UUID):
            try:
                ctx = AuthenticatedUserContext(
                    user_id=cid,
                    platform_role=PlatformRole.CITIZEN,
                    is_active=True,
                    taluka_name="Nanded",
                    preferred_language=PreferredLanguage.ENGLISH,
                    department_memberships=(),
                )
                req = GrievanceCreateRequest(
                    title="Concurrent pothole submission",
                    description="Testing concurrent submission under active V4 shared advisory lock.",
                    category_id="C001",
                    taluka_name="Nanded",
                    original_language=PreferredLanguage.ENGLISH,
                    policy_revision=active_rev,
                    answers={"landmark": "Main Chowk", "access_blocked": False, "days_seen": 2},
                )
                barrier.wait(timeout=10)
                with SessionLocal() as s:
                    r, _ = _make_grievance_service(s, clock=lambda: now).submit_grievance(
                        ctx, req, idempotency_key=uuid4()
                    )
                    results.append(r.grievance_id)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_worker, args=(c1,))
        t2 = threading.Thread(target=_worker, args=(c2,))
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)

        assert not errors, f"Concurrent submission errors: {errors}"
        assert len(results) == 2 and len(set(results)) == 2
    finally:
        engine.dispose()
