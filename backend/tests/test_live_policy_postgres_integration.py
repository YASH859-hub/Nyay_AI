"""Isolated PostgreSQL 17 integration, concurrency & fault-injection tests for Extension 01.

Every test runs against its own freshly cloned disposable PostgreSQL 17 database
(`CREATE DATABASE nyay_grievance_test_e01_<hex> WITH TEMPLATE nyay_grievance_test`),
ensuring 100% execution-order independence without disabling triggers, deleting
append-only audit rows, or mutating the shared baseline template database.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import os
import re
import threading
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.core.config import Settings
from backend.app.models.grievance import Grievance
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
from scripts.ci.verify_extension_01_postgres import (
    EXPECTED_TEST_DB,
    EXPECTED_TEST_MARKER,
    EXPECTED_TEST_USER,
    capture_baseline_fingerprints,
    compare_baseline_fingerprints,
    validate_disposable_database_url,
)
from scripts.verify_live_policy import (
    _make_synthetic_zip,
    _synthetic_complete_v2_v4_csvs,
    _synthetic_v2_v4_csvs,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true",
        reason="PostgreSQL 17 integration tests require RUN_DB_INTEGRATION_TESTS=true",
    ),
]

_SCRATCH_DB_PREFIX = "nyay_grievance_test_e01_"
_SCRATCH_DB_PATTERN = re.compile(r"^nyay_grievance_test_e01_[0-9a-f]{12}$")


def _replace_db_in_validated_url(raw_url: str, target_db: str) -> str:
    parsed = urlsplit(raw_url)
    return urlunsplit(
        (parsed.scheme, parsed.netloc, f"/{target_db}", parsed.query, parsed.fragment)
    )


def _validated_disposable_engine(raw_url: str | None = None):
    """Strictly verify isolated local PostgreSQL 17 test database before any mutation."""
    if os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true":
        raise RuntimeError(
            "RUN_DB_INTEGRATION_TESTS=true is required for E01 PG17 tests."
        )
    if os.getenv("TEST_DISPOSABLE_MUTATION", "").strip().lower() != "true":
        raise RuntimeError(
            "TEST_DISPOSABLE_MUTATION=true is required for E01 PG17 tests."
        )
    validated_url = validate_disposable_database_url(
        raw_url if raw_url is not None else os.getenv("TEST_DATABASE_URL")
    )

    engine = create_engine(validated_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            cur_db, cur_user, ver_num = conn.execute(
                text(
                    "SELECT pg_catalog.current_database(), CURRENT_USER, "
                    "pg_catalog.current_setting('server_version_num')::integer"
                )
            ).one()
            if cur_db != EXPECTED_TEST_DB or cur_user != EXPECTED_TEST_USER:
                raise RuntimeError(
                    f"Connected DB/user mismatch: {cur_db!r}/{cur_user!r}."
                )
            if int(ver_num) < 170000 or int(ver_num) >= 180000:
                raise RuntimeError(
                    f"Expected PostgreSQL 17, got server_version_num={ver_num}."
                )
            marker = conn.execute(
                text(
                    "SELECT marker FROM app.test_environment_marker "
                    "WHERE marker = :m LIMIT 1"
                ),
                {"m": EXPECTED_TEST_MARKER},
            ).scalar_one_or_none()
            if marker != EXPECTED_TEST_MARKER:
                raise RuntimeError(
                    f"Missing required disposable DB marker {EXPECTED_TEST_MARKER!r}."
                )
        return engine
    except Exception:
        engine.dispose()
        raise


@contextmanager
def _isolated_disposable_db():
    """Clone validated nyay_grievance_test into a dedicated per-test PG17 scratch DB."""
    base_url = validate_disposable_database_url(os.getenv("TEST_DATABASE_URL"))
    base_engine = _validated_disposable_engine(base_url)
    base_engine.dispose()

    scratch_db = f"{_SCRATCH_DB_PREFIX}{uuid4().hex[:12]}"
    if not _SCRATCH_DB_PATTERN.fullmatch(scratch_db):
        raise RuntimeError("Generated scratch database name failed safety validation.")

    admin_url = _replace_db_in_validated_url(base_url, "postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    try:
        with admin_engine.connect() as conn:
            conn.execute(
                text(f'CREATE DATABASE "{scratch_db}" WITH TEMPLATE "{EXPECTED_TEST_DB}"')
            )
    finally:
        admin_engine.dispose()

    scratch_url = _replace_db_in_validated_url(base_url, scratch_db)
    test_engine = create_engine(scratch_url, pool_pre_ping=True)
    try:
        with test_engine.connect() as conn:
            cur_db, cur_user, ver_num = conn.execute(
                text(
                    "SELECT pg_catalog.current_database(), CURRENT_USER, "
                    "pg_catalog.current_setting('server_version_num')::integer"
                )
            ).one()
            if cur_db != scratch_db or cur_user != EXPECTED_TEST_USER:
                raise RuntimeError("Isolated scratch database identity mismatch.")
            if int(ver_num) < 170000 or int(ver_num) >= 180000:
                raise RuntimeError(f"Expected PG17 in scratch DB, got {ver_num}.")
            marker = conn.execute(
                text(
                    "SELECT marker FROM app.test_environment_marker "
                    "WHERE marker = :m LIMIT 1"
                ),
                {"m": EXPECTED_TEST_MARKER},
            ).scalar_one_or_none()
            if marker != EXPECTED_TEST_MARKER:
                raise RuntimeError("Scratch DB missing disposable marker.")

        SessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
        yield test_engine, SessionLocal
    finally:
        test_engine.dispose()
        if _SCRATCH_DB_PATTERN.fullmatch(scratch_db):
            cleanup_engine = create_engine(
                admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True
            )
            try:
                with cleanup_engine.connect() as conn:
                    conn.execute(
                        text(f'DROP DATABASE IF EXISTS "{scratch_db}" WITH (FORCE)')
                    )
            finally:
                cleanup_engine.dispose()


def _build_local_packs():
    return _synthetic_complete_v2_v4_csvs()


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


def _seed_user(
    session,
    *,
    role: str,
    taluka: str = "Nanded",
    preferred_language: str = "en",
    display_name: str | None = None,
) -> UUID:
    """Seed synthetic auth user + complete app.profiles row and verify readback & completeness."""
    uid = uuid4()
    resolved_name = display_name or f"Synthetic {role} {taluka}"
    session.execute(
        text(
            "INSERT INTO auth.users (id, email) "
            "VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"
        ),
        {"id": uid, "email": f"{role.lower()}-{uid.hex[:8]}@example.invalid"},
    )
    session.execute(
        text(
            "INSERT INTO app.profiles "
            "(id, platform_role, display_name, preferred_language, taluka_name, is_active) "
            "VALUES (:id, :role, :name, :lang, :taluka, true) "
            "ON CONFLICT (id) DO UPDATE SET "
            "platform_role = EXCLUDED.platform_role, "
            "display_name = EXCLUDED.display_name, "
            "preferred_language = EXCLUDED.preferred_language, "
            "taluka_name = EXCLUDED.taluka_name, "
            "is_active = EXCLUDED.is_active"
        ),
        {
            "id": uid,
            "role": role,
            "name": resolved_name,
            "lang": preferred_language,
            "taluka": taluka,
        },
    )
    session.flush()

    # FIX-04: Explicit database readback & production completeness verification
    stored = ProfileRepository(session).get_profile_by_id(uid)
    assert stored is not None, "Seeded profile was not persisted."
    assert stored.id == uid
    assert stored.platform_role == role
    assert stored.display_name == resolved_name
    assert stored.preferred_language == preferred_language
    assert stored.taluka_name == taluka
    assert stored.is_active is True

    if role == PlatformRole.CITIZEN.value:
        svc = _make_grievance_service(session, clock=lambda: datetime.now(UTC))
        svc._ensure_complete_citizen_profile(uid)

    return uid


def _activate_versions(
    SessionLocal,
    *,
    admin_id: UUID,
    packs: dict[str, dict[str, str]],
    versions: tuple[str, ...],
) -> str:
    """Explicitly activate the requested policy sequence and return the final active revision."""
    with SessionLocal() as session:
        cur_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision

    for ver in versions:
        load_res = load_policy_snapshot_from_zip(
            _make_synthetic_zip(ver, packs[ver]), requested_version=ver
        )
        assert load_res.valid and load_res.snapshot is not None
        with SessionLocal() as session:
            act, _ = LivePolicyAdminService(session).activate_snapshot(
                load_result=load_res,
                actor_user_id=admin_id,
                expected_policy_revision=cur_rev,
                expected_snapshot_fingerprint=load_res.snapshot.snapshot_fingerprint,
            )
            session.commit()
            cur_rev = act.policy_revision
    return cur_rev


def _insert_v1_grievance(
    session,
    *,
    citizen_id: UUID,
    status: str = "SUBMITTED",
    submitted_at: datetime,
    taluka_name: str = "Nanded",
) -> UUID:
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
                :id, :trk, :cid, 'Pothole near bus stand',
                'Large pothole near main bus stand causing commuter hazard.',
                'en', 'C001', 'D001', :taluka, :status, 'HIGH', 5, :due,
                false, false, true, 'WEB', :sub
            )
            """
        ),
        {
            "id": gid,
            "trk": trk,
            "cid": citizen_id,
            "taluka": taluka_name,
            "status": status,
            "due": sla_due_at,
            "sub": submitted_at,
        },
    )
    session.flush()
    return gid


# ---------------------------------------------------------------------------
# TEST 1: Independent V1 -> V2 -> invalid V3 (all 4) -> V3 -> V4 lifecycle,
#         FIX-05 effective SLA propagation, append-only triggers & preservation
# ---------------------------------------------------------------------------


def test_pg_01_v1_to_v4_lifecycle_effective_deadlines_and_append_only_triggers():
    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (engine, SessionLocal):
        with engine.connect() as conn:
            fp_before = capture_baseline_fingerprints(conn)

        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            open_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            closed_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="CLOSED", submitted_at=sub_dt
            )
            session.commit()
            orig_tracking = session.get(Grievance, open_gid).tracking_number  # type: ignore[union-attr]

        # 1. Verify clean V1 baseline
        with SessionLocal() as session:
            v1_active = DatabaseLivePolicyResolver(session).get_active_policy()
            assert v1_active.policy_version == "V1"
            v1_rev = v1_active.policy_revision

        # 2. Preview V2 (must not mutate active policy)
        v2_zip = _make_synthetic_zip("V2", packs["V2"])
        with SessionLocal() as session:
            prev = LivePolicyAdminService(session).preview_archive(
                zip_bytes=v2_zip, requested_version="V2"
            )
            assert prev.valid and prev.snapshot_fingerprint is not None
            v2_fp = prev.snapshot_fingerprint
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V1"

        # 3. Stale revision & fingerprint mismatch -> 409 PolicyConflictError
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

        # 4. Activate V2 atomically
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
            assert g_open.tracking_number == orig_tracking
            assert g_open.department_id == "D021"
            assert g_open.sla_days == 5 and g_open.sla_due_at == sub_dt + timedelta(days=5)
            assert g_closed.department_id == "D001"
            proj = GrievanceRepository(session).get_for_staff_departments(
                frozenset({"D021"}), open_gid
            )
            assert proj is not None
            assert proj.resolved_sla_days == 4
            assert proj.resolved_sla_due_at == sub_dt + timedelta(days=4)
            # Previous department D001 loses access immediately after rerouting
            assert (
                GrievanceRepository(session).get_for_staff_departments(
                    frozenset({"D001"}), open_gid
                )
                is None
            )

        # 5. Repeated V2 activation -> idempotent replay, zero duplicate events
        with SessionLocal() as session:
            replay, replay_evs = LivePolicyAdminService(session).activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v2.policy_revision,
                expected_snapshot_fingerprint=v2_fp,
            )
            session.commit()
            assert replay.idempotent_replay is True and replay_evs == []

        # 6. All four invalid V3 failure classes leave V2 intact with zero partial activation
        invalid_variants: list[dict[str, str]] = []
        v3_dup = dict(packs["V3"])
        v3_dup["grievance_category_master.csv"] += (
            "C001,Roads,Dup,D021,Road Inspection Cell,Officer,2,False,False,HIGH,True,Note,landmark,before_after\n"
        )
        invalid_variants.append(v3_dup)

        v3_dept = dict(packs["V3"])
        v3_dept["grievance_category_master.csv"] = v3_dept[
            "grievance_category_master.csv"
        ].replace("D021", "D999", 1)
        invalid_variants.append(v3_dept)

        v3_field = dict(packs["V3"])
        v3_field["grievance_category_master.csv"] = v3_field[
            "grievance_category_master.csv"
        ].replace("landmark|access_blocked", "landmark|nonexistent_field", 1)
        invalid_variants.append(v3_field)

        v3_unsafe = dict(packs["V3"])
        v3_unsafe["grievance_category_master.csv"] = v3_unsafe[
            "grievance_category_master.csv"
        ].replace("True,True,CRITICAL,False", "True,True,CRITICAL,True", 1)
        invalid_variants.append(v3_unsafe)

        for variant in invalid_variants:
            bad_load = load_policy_snapshot_from_zip(
                _make_synthetic_zip("V3", variant), requested_version="V3"
            )
            assert not bad_load.valid
            with SessionLocal() as session:
                with pytest.raises(PolicyValidationError):
                    LivePolicyAdminService(session).activate_snapshot(
                        load_result=bad_load,
                        actor_user_id=admin_id,
                        expected_policy_revision=act_v2.policy_revision,
                        expected_snapshot_fingerprint="a" * 64,
                    )
                session.rollback()
                assert (
                    DatabaseLivePolicyResolver(session).get_active_policy().policy_version
                    == "V2"
                )

        # 7. Citizen submits V2 landmark answer; optimistic concurrency 409 & unknown key 422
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
                    GrievanceAnswersPatchRequest(
                        expected_version=cur_ver + 5, answers={"landmark": "Bus Stand"}
                    ),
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

        # 8. Activate V3 -> 2d deadline (2026-12-31), landmark retained, only access_blocked requested
        v3_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V3", packs["V3"]), requested_version="V3"
        )
        assert v3_load.valid and v3_load.snapshot is not None
        with SessionLocal() as session:
            act_v3, _ = LivePolicyAdminService(session).activate_snapshot(
                load_result=v3_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v2.policy_revision,
                expected_snapshot_fingerprint=v3_load.snapshot.snapshot_fingerprint,
            )
            session.commit()

        eval_clock = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
        with SessionLocal() as session:
            eff_v3 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=open_gid
            )
            assert eff_v3.missing_fields == ("access_blocked",)
            assert eff_v3.evidence_mode is EvidenceMode.BEFORE_AFTER

            overdue_page = GrievanceRepository(session).list_for_staff_departments(
                frozenset({"D021"}),
                filters=StaffGrievanceFilters(overdue=True),
                now=eval_clock,
            )
            assert any(item.id == open_gid for item in overdue_page.items)
            sla_cands = NotificationRepository(session).list_active_grievances_for_sla(
                limit=100
            )
            matched_cand = next(c for c in sla_cands if c.grievance_id == open_gid)
            assert matched_cand.sla_days == 2
            assert matched_cand.sla_due_at == sub_dt + timedelta(days=2)

        # 9. Activate V4 -> 3d deadline (2027-01-01), evidence before_after, escalation 12|6
        v4_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V4", packs["V4"]), requested_version="V4"
        )
        assert v4_load.valid and v4_load.snapshot is not None
        with SessionLocal() as session:
            LivePolicyAdminService(session).activate_snapshot(
                load_result=v4_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v3.policy_revision,
                expected_snapshot_fingerprint=v4_load.snapshot.snapshot_fingerprint,
            )
            session.commit()

        with SessionLocal() as session:
            eff_v4 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=open_gid
            )
            assert eff_v4.policy_version == "V4"
            assert eff_v4.effective_sla_days == 3
            assert eff_v4.effective_deadline == sub_dt + timedelta(days=3)
            assert eff_v4.original_deadline == sub_dt + timedelta(days=5)
            assert eff_v4.evidence_mode is EvidenceMode.BEFORE_AFTER
            assert eff_v4.escalation_hours_str == "12|6"
            assert eff_v4.missing_fields == ("access_blocked", "days_seen")

            # Append-only triggers reject UPDATE, DELETE, and TRUNCATE on both audit tables
            for stmt in (
                "UPDATE app.policy_activation_events SET event_status = 'FAILED'",
                "DELETE FROM app.policy_activation_events",
                "TRUNCATE TABLE app.policy_activation_events",
                "UPDATE app.grievance_policy_history SET policy_version = 'V9'",
                "DELETE FROM app.grievance_policy_history",
            ):
                with pytest.raises(DBAPIError):
                    session.execute(text(stmt))
                session.rollback()

        with engine.connect() as conn:
            fp_after = capture_baseline_fingerprints(conn)
        ok, problems = compare_baseline_fingerprints(fp_before, fp_after)
        assert ok, f"Baseline preservation drift detected: {problems}"


# ---------------------------------------------------------------------------
# TEST 2: FIX-03 Local rule submission receipt & protected override guard
# ---------------------------------------------------------------------------


def test_pg_02_fix03_local_rule_submission_receipt_matches_persisted_row():
    packs = _build_local_packs()
    now = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Mudkhed")
            session.commit()

        active_rev = _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2", "V3", "V4")
        )

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Mudkhed",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with SessionLocal() as session:
            svc = _make_grievance_service(session, clock=lambda: now)
            req = GrievanceCreateRequest(
                title="Road pothole in Mudkhed",
                description="Large road pothole causing traffic hazard near Mudkhed market.",
                category_id="C001",
                taluka_name="Mudkhed",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision=active_rev,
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

            # Persisted DB row matches receipt
            stored = session.get(Grievance, receipt.grievance_id)
            assert stored is not None
            assert stored.department_id == "D001"
            assert stored.sla_days == 2
            assert stored.auto_resolution_allowed is False

            # Replay returns identical receipt
            replay_r, was_replayed = svc.submit_grievance(
                citizen_ctx, req, idempotency_key=ikey
            )
            assert was_replayed is True
            assert replay_r == receipt

            # Protected C017 in Mudkhed has local require_review=False, which MUST NOT weaken master protection
            c017_req = GrievanceCreateRequest(
                title="Protected welfare grievance in Mudkhed",
                description="Sensitive women safety grievance in Mudkhed requiring strict human review.",
                category_id="C017",
                taluka_name="Mudkhed",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision=active_rev,
                answers={"recurring": True},
            )
            r_prot, _ = svc.submit_grievance(citizen_ctx, c017_req, idempotency_key=uuid4())
            assert r_prot.is_sensitive is True
            assert r_prot.identity_hiding is True
            assert r_prot.auto_resolution_allowed is False
            eff_prot = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=r_prot.grievance_id
            )
            assert eff_prot.human_review_required is True
            assert eff_prot.auto_resolution_eligible is False


# ---------------------------------------------------------------------------
# TEST 3: FIX-04 Stale policy revision, unknown keys, and urgent protected intake
# ---------------------------------------------------------------------------


def test_pg_03_fix04_stale_revision_unknown_keys_and_urgent_protected_intake():
    packs = _build_local_packs()
    now = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            session.commit()

        active_rev = _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2", "V3", "V4")
        )

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        with SessionLocal() as session:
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
            fresh_req = stale_req.model_copy(update={"policy_revision": active_rev})
            receipt, _ = svc.submit_grievance(citizen_ctx, fresh_req, idempotency_key=ikey)
            assert receipt.department_id == "D021" and receipt.sla_days == 3

            # 2. Unknown answer key -> 422 INVALID_DYNAMIC_ANSWERS
            bad_ans_req = fresh_req.model_copy(
                update={
                    "answers": {
                        "landmark": "Station",
                        "access_blocked": False,
                        "days_seen": 2,
                        "evil_key": 1,
                    }
                }
            )
            with pytest.raises(PolicyValidationError) as exc_bad:
                svc.submit_grievance(citizen_ctx, bad_ans_req, idempotency_key=uuid4())
            assert exc_bad.value.error_code == "INVALID_DYNAMIC_ANSWERS"
            session.rollback()

            # 3. Ordinary missing required answers -> 422 DYNAMIC_ANSWERS_INCOMPLETE
            missing_req = fresh_req.model_copy(update={"answers": {"landmark": "Station"}})
            with pytest.raises(PolicyValidationError) as exc_miss:
                svc.submit_grievance(citizen_ctx, missing_req, idempotency_key=uuid4())
            assert exc_miss.value.error_code == "DYNAMIC_ANSWERS_INCOMPLETE"
            session.rollback()

            # 4. Protected C017 with missing answers -> recorded immediately with follow-up!
            c017_req = GrievanceCreateRequest(
                title="Urgent safety concern",
                description="Immediate safety concern requiring urgent human intervention.",
                category_id="C017",
                taluka_name="Nanded",
                original_language=PreferredLanguage.ENGLISH,
                policy_revision=active_rev,
                answers={},
            )
            r_c017, _ = svc.submit_grievance(citizen_ctx, c017_req, idempotency_key=uuid4())
            assert r_c017.is_sensitive is True
            assert r_c017.auto_resolution_allowed is False
            eff_c017 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=r_c017.grievance_id
            )
            assert eff_c017.requires_follow_up is True


# ---------------------------------------------------------------------------
# TEST 4: FIX-06 Durable reconciliation deliveries, consumer failure & recovery
# ---------------------------------------------------------------------------


def test_pg_04_fix06_durable_reconciliation_deliveries_failure_and_recovery():
    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            open_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            session.commit()

        # 1. Activate V2 (routing D001->D021 + SLA 5d->4d) -> 1 history event, 2 deliveries (1 E03 + 1 E05/E07)
        v2_rev = _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2",)
        )
        with SessionLocal() as check_v2:
            v2_deliveries = LivePolicyRepository(
                check_v2
            ).list_reconciliation_deliveries_for_grievance(open_gid)
            assert len(v2_deliveries) == 2
            assert sorted(d.consumer_name for d in v2_deliveries) == sorted(
                [DEVEN_E03_CONSUMER, RAJ_E05_E07_CONSUMER]
            )
            assert all(d.delivery_status == "AWAITING_CONSUMER" for d in v2_deliveries)

        # Repeated V2 activation -> idempotent replay, ZERO duplicate deliveries
        v2_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V2", packs["V2"]), requested_version="V2"
        )
        assert v2_load.valid and v2_load.snapshot is not None
        with SessionLocal() as replay_s:
            rep, rep_evs = LivePolicyAdminService(replay_s).activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=v2_rev,
                expected_snapshot_fingerprint=v2_load.snapshot.snapshot_fingerprint,
            )
            replay_s.commit()
            assert rep.idempotent_replay is True and rep_evs == []
        with SessionLocal() as check_replay:
            assert (
                len(
                    LivePolicyRepository(
                        check_replay
                    ).list_reconciliation_deliveries_for_grievance(open_gid)
                )
                == 2
            )

        # 2. Activate V3 (department stays D021, SLA 4d->2d) -> cumulative 2 history events, 3 deliveries (1 E03 + 2 E05/E07)
        _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V3",)
        )
        with SessionLocal() as check_v3:
            hist_cnt = check_v3.execute(
                text(
                    "SELECT COUNT(*) FROM app.grievance_policy_history "
                    "WHERE grievance_id = :gid"
                ),
                {"gid": open_gid},
            ).scalar_one()
            assert hist_cnt == 2
            v3_deliveries = LivePolicyRepository(
                check_v3
            ).list_reconciliation_deliveries_for_grievance(open_gid)
            assert len(v3_deliveries) == 3
            e03_rows = [d for d in v3_deliveries if d.consumer_name == DEVEN_E03_CONSUMER]
            raj_rows = [d for d in v3_deliveries if d.consumer_name == RAJ_E05_E07_CONSUMER]
            assert len(e03_rows) == 1
            assert len(raj_rows) == 2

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

        # 3. Unregistered consumers remain honestly AWAITING_CONSUMER (zero false completions)
        empty_registry = PolicyReconciliationRegistry()
        summary_unreg = dispatch_pending_reconciliation_deliveries(_open_tx, empty_registry)
        assert summary_unreg.scanned == 3  # V2: Deven+Raj (2), V3: Raj only (1)
        assert summary_unreg.awaiting_consumer == 3
        assert summary_unreg.completed == 0

        # 4. Flaky Deven fails once; Raj succeeds twice -> Raj completes (2), Deven stays PENDING (1)
        deven_calls = {"n": 0}
        raj_events: list[GrievancePolicyChangedEvent] = []

        class _FlakyDeven:
            def on_grievance_policy_changed(
                self, event: GrievancePolicyChangedEvent
            ) -> None:
                deven_calls["n"] += 1
                if deven_calls["n"] == 1:
                    raise RuntimeError("transient_e03_timeout")

        class _OkRaj:
            def on_grievance_policy_changed(
                self, event: GrievancePolicyChangedEvent
            ) -> None:
                raj_events.append(event)

        reg = PolicyReconciliationRegistry()
        reg.register(DEVEN_E03_CONSUMER, _FlakyDeven())
        reg.register(RAJ_E05_E07_CONSUMER, _OkRaj())

        s1 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s1.completed == 2  # Both Raj deliveries completed despite Deven exception
        assert s1.retry_pending == 1  # Deven preserved durably as PENDING
        assert s1.failed == 0

        # 5. Recovery pass -> Deven now succeeds; zero duplicate Raj calls!
        raj_count_before = len(raj_events)
        s2 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s2.completed == 1
        assert s2.retry_pending == 0 and s2.failed == 0
        assert len(raj_events) == raj_count_before

        # 6. Third pass -> idempotent zero remaining work
        s3 = dispatch_pending_reconciliation_deliveries(_open_tx, reg)
        assert s3.scanned == 0


# ---------------------------------------------------------------------------
# TEST 5: FIX-05 ScheduledSlaMonitor evaluates effective deadline (not stale V1)
# ---------------------------------------------------------------------------


def test_pg_05_fix05_sla_monitor_evaluates_effective_deadline():
    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    # 2027-01-01 is past V3 2-day effective deadline (2026-12-31), BEFORE V1 5-day deadline (2027-01-03)!
    eval_now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            session.commit()

        _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2", "V3")
        )

        monitor = ScheduledSlaMonitor(
            SessionLocal,
            settings=Settings(
                _env_file=None, sla_monitor_enabled=True, notifications_enabled=True
            ),
            clock=lambda: eval_now,
            enabled=True,
        )
        run1 = monitor.run_once()
        assert run1.scanned == 1
        assert run1.claims_created == 1
        # Second run at same clock creates zero duplicate claims
        run2 = monitor.run_once()
        assert run2.claims_created == 0


# ---------------------------------------------------------------------------
# TEST 6: Concurrent submissions serialize cleanly without cross-citizen leakage
# ---------------------------------------------------------------------------


def test_pg_06_concurrent_submissions_serialize_cleanly_under_policy_lock():
    packs = _build_local_packs()
    now = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            c_nanded = _seed_user(session, role="CITIZEN", taluka="Nanded")
            c_mudkhed = _seed_user(session, role="CITIZEN", taluka="Mudkhed")
            session.commit()

        active_rev = _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2", "V3", "V4")
        )

        barrier = threading.Barrier(2)
        results: dict[str, tuple[UUID, str]] = {}
        errors: list[Exception] = []
        lock = threading.Lock()

        def _worker(label: str, cid: UUID, taluka: str):
            try:
                ctx = AuthenticatedUserContext(
                    user_id=cid,
                    platform_role=PlatformRole.CITIZEN,
                    is_active=True,
                    taluka_name=taluka,
                    preferred_language=PreferredLanguage.ENGLISH,
                    department_memberships=(),
                )
                req = GrievanceCreateRequest(
                    title=f"Concurrent pothole in {taluka}",
                    description=f"Testing concurrent submission for {taluka} under active V4 lock.",
                    category_id="C001",
                    taluka_name=taluka,
                    original_language=PreferredLanguage.ENGLISH,
                    policy_revision=active_rev,
                    answers={
                        "landmark": f"{taluka} Chowk",
                        "access_blocked": False,
                        "days_seen": 2,
                    },
                )
                barrier.wait(timeout=10)
                with SessionLocal() as s:
                    r, _ = _make_grievance_service(s, clock=lambda: now).submit_grievance(
                        ctx, req, idempotency_key=uuid4()
                    )
                    with lock:
                        results[label] = (r.grievance_id, r.tracking_number)
            except Exception as exc:
                with lock:
                    errors.append(exc)

        t1 = threading.Thread(target=_worker, args=("nanded", c_nanded, "Nanded"))
        t2 = threading.Thread(target=_worker, args=("mudkhed", c_mudkhed, "Mudkhed"))
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)

        assert not t1.is_alive() and not t2.is_alive(), "Worker thread did not terminate cleanly."
        assert not errors, f"Concurrent submission errors: {errors}"
        assert len(results) == 2

        gid_n, trk_n = results["nanded"]
        gid_m, trk_m = results["mudkhed"]
        assert gid_n != gid_m
        assert trk_n != trk_m

        # Verify committed records via a fresh session with zero cross-citizen leakage
        with SessionLocal() as verify_session:
            row_n = verify_session.get(Grievance, gid_n)
            row_m = verify_session.get(Grievance, gid_m)
            assert row_n is not None and row_m is not None
            assert row_n.citizen_id == c_nanded and row_n.taluka_name == "Nanded"
            assert row_n.department_id == "D021" and row_n.sla_days == 3
            assert row_m.citizen_id == c_mudkhed and row_m.taluka_name == "Mudkhed"
            assert row_m.department_id == "D001" and row_m.sla_days == 2


# ---------------------------------------------------------------------------
# TEST 7: Concurrent policy activation (exclusive lock) vs submission (shared lock)
# ---------------------------------------------------------------------------


def test_pg_07_concurrent_policy_activation_versus_grievance_submission():
    packs = _build_local_packs()
    now = datetime(2026, 12, 29, 11, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            v1_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision
            session.commit()

        v2_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V2", packs["V2"]), requested_version="V2"
        )
        assert v2_load.valid and v2_load.snapshot is not None

        barrier = threading.Barrier(2)
        outcome: dict[str, object] = {}
        errors: list[Exception] = []
        lock = threading.Lock()

        def _activator():
            try:
                barrier.wait(timeout=10)
                with SessionLocal() as s:
                    act, _ = LivePolicyAdminService(s).activate_snapshot(
                        load_result=v2_load,
                        actor_user_id=admin_id,
                        expected_policy_revision=v1_rev,
                        expected_snapshot_fingerprint=v2_load.snapshot.snapshot_fingerprint,
                    )
                    s.commit()
                    with lock:
                        outcome["v2_rev"] = act.policy_revision
            except Exception as exc:
                with lock:
                    errors.append(exc)

        def _submitter():
            try:
                ctx = AuthenticatedUserContext(
                    user_id=citizen_id,
                    platform_role=PlatformRole.CITIZEN,
                    is_active=True,
                    taluka_name="Nanded",
                    preferred_language=PreferredLanguage.ENGLISH,
                    department_memberships=(),
                )
                req = GrievanceCreateRequest(
                    title="Race pothole submission",
                    description="Concurrent submission racing with V1 to V2 policy activation.",
                    category_id="C001",
                    taluka_name="Nanded",
                    original_language=PreferredLanguage.ENGLISH,
                    policy_revision=v1_rev,
                    answers={},
                )
                barrier.wait(timeout=10)
                with SessionLocal() as s:
                    try:
                        r, _ = _make_grievance_service(s, clock=lambda: now).submit_grievance(
                            ctx, req, idempotency_key=uuid4()
                        )
                        with lock:
                            outcome["submit_status"] = "committed_before_v2"
                            outcome["grievance_id"] = r.grievance_id
                    except PolicyConflictError as conflict:
                        s.rollback()
                        assert conflict.error_code == "POLICY_REVISION_STALE"
                        with lock:
                            outcome["submit_status"] = "rejected_stale_after_v2"
            except Exception as exc:
                with lock:
                    errors.append(exc)

        t_act = threading.Thread(target=_activator)
        t_sub = threading.Thread(target=_submitter)
        t_act.start()
        t_sub.start()
        t_act.join(timeout=20)
        t_sub.join(timeout=20)

        assert not t_act.is_alive() and not t_sub.is_alive(), "Concurrent thread hung."
        assert not errors, f"Unexpected concurrent errors: {errors}"
        assert "v2_rev" in outcome
        assert outcome.get("submit_status") in {
            "committed_before_v2",
            "rejected_stale_after_v2",
        }

        # Verify strict serializability in a fresh session regardless of winning interleaving
        with SessionLocal() as verify_session:
            active = DatabaseLivePolicyResolver(verify_session).get_active_policy()
            assert active.policy_version == "V2"
            if outcome["submit_status"] == "committed_before_v2":
                gid = outcome["grievance_id"]
                assert isinstance(gid, UUID)
                g = verify_session.get(Grievance, gid)
                assert g is not None
                # Must have been atomically reassessed to V2 (D021, 4d)
                assert g.department_id == "D021"
                eff = DatabaseLivePolicyResolver(
                    verify_session
                ).get_effective_policy_for_grievance(grievance_id=gid)
                assert eff.policy_version == "V2" and eff.effective_sla_days == 4
            else:
                # Zero corrupt partial grievances left behind; retry under V2 succeeds
                count = verify_session.execute(
                    text("SELECT COUNT(*) FROM app.grievances WHERE citizen_id = :cid"),
                    {"cid": citizen_id},
                ).scalar_one()
                assert count == 0
                ctx = AuthenticatedUserContext(
                    user_id=citizen_id,
                    platform_role=PlatformRole.CITIZEN,
                    is_active=True,
                    taluka_name="Nanded",
                    preferred_language=PreferredLanguage.ENGLISH,
                    department_memberships=(),
                )
                retry_req = GrievanceCreateRequest(
                    title="Race pothole submission",
                    description="Concurrent submission retrying cleanly with active V2 revision.",
                    category_id="C001",
                    taluka_name="Nanded",
                    original_language=PreferredLanguage.ENGLISH,
                    policy_revision=active.policy_revision,
                    answers={"landmark": "Bus Stand"},
                )
                r2, _ = _make_grievance_service(
                    verify_session, clock=lambda: now
                ).submit_grievance(ctx, retry_req, idempotency_key=uuid4())
                assert r2.department_id == "D021" and r2.sla_days == 4


# ---------------------------------------------------------------------------
# TEST 8: FIX-01 Strict version columns, completeness & open-grievance coverage
# ---------------------------------------------------------------------------


def test_pg_08_fix01_strict_version_columns_completeness_and_open_case_coverage():
    packs = _build_local_packs()
    small_packs = _synthetic_v2_v4_csvs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            session.commit()

        # 1. Incomplete V2 snapshot (only 4 depts, 3 cats) rejected by validate, preview & activate
        incomplete_v2_zip = _make_synthetic_zip("V2", small_packs["V2"])
        with SessionLocal() as session:
            svc = LivePolicyAdminService(session)
            val_res = svc.validate_archive(zip_bytes=incomplete_v2_zip, requested_version="V2")
            assert val_res.valid is False
            assert any(e.code == "INCOMPLETE_CATEGORY_SET" for e in val_res.errors)

            prev_res = svc.preview_archive(zip_bytes=incomplete_v2_zip, requested_version="V2")
            assert prev_res.valid is False

            v1_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision
            raw_small_load = load_policy_snapshot_from_zip(
                incomplete_v2_zip, requested_version="V2", enforce_completeness=False
            )
            assert raw_small_load.valid and raw_small_load.snapshot is not None
            with pytest.raises(PolicyValidationError):
                svc.activate_snapshot(
                    load_result=raw_small_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=v1_rev,
                    expected_snapshot_fingerprint=raw_small_load.snapshot.snapshot_fingerprint,
                )
            session.rollback()
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V1"

        # 2. Valid complete V2 succeeds cleanly after invalid attempt
        v2_rev = _activate_versions(
            SessionLocal, admin_id=admin_id, packs=packs, versions=("V2",)
        )

        # 3. V3 missing evidence_mode column is rejected and leaves V2 active
        v3_no_ev = dict(packs["V3"])
        v3_no_ev_lines = v3_no_ev["grievance_category_master.csv"].splitlines()
        v3_no_ev["grievance_category_master.csv"] = (
            "\n".join(line.rsplit(",", 1)[0] for line in v3_no_ev_lines) + "\n"
        )
        v3_no_ev_zip = _make_synthetic_zip("V3", v3_no_ev)
        with SessionLocal() as session:
            val_v3 = LivePolicyAdminService(session).validate_archive(
                zip_bytes=v3_no_ev_zip, requested_version="V3"
            )
            assert val_v3.valid is False
            assert any(e.code == "MISSING_REQUIRED_COLUMN" for e in val_v3.errors)
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V2"

        # 4. Valid V3 succeeds, then V4 missing escalation_hours is rejected leaving V3 active
        _activate_versions(SessionLocal, admin_id=admin_id, packs=packs, versions=("V3",))
        v4_no_esc = dict(packs["V4"])
        v4_no_esc_lines = v4_no_esc["grievance_category_master.csv"].splitlines()
        v4_no_esc["grievance_category_master.csv"] = (
            "\n".join(line.rsplit(",", 1)[0] for line in v4_no_esc_lines) + "\n"
        )
        with SessionLocal() as session:
            val_v4 = LivePolicyAdminService(session).validate_archive(
                zip_bytes=_make_synthetic_zip("V4", v4_no_esc), requested_version="V4"
            )
            assert val_v4.valid is False
            assert any(e.code == "MISSING_REQUIRED_COLUMN" for e in val_v4.errors)
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V3"


# ---------------------------------------------------------------------------
# TEST 9: FIX-02 Ordered policy activation & concurrent sequence safety
# ---------------------------------------------------------------------------


def test_pg_09_fix02_ordered_policy_activation_and_concurrent_sequence_safety():
    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            open_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            v1_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision
            session.commit()

        v2_zip = _make_synthetic_zip("V2", packs["V2"])
        v3_zip = _make_synthetic_zip("V3", packs["V3"])
        v4_zip = _make_synthetic_zip("V4", packs["V4"])
        v2_load = load_policy_snapshot_from_zip(v2_zip, requested_version="V2", enforce_completeness=True)
        v3_load = load_policy_snapshot_from_zip(v3_zip, requested_version="V3", enforce_completeness=True)
        v4_load = load_policy_snapshot_from_zip(v4_zip, requested_version="V4", enforce_completeness=True)
        assert v2_load.snapshot and v3_load.snapshot and v4_load.snapshot

        # 1. From V1, V1->V3 and V1->V4 rejected with 409 INVALID_POLICY_VERSION_TRANSITION
        with SessionLocal() as session:
            svc = LivePolicyAdminService(session)
            prev_jump = svc.preview_archive(zip_bytes=v3_zip, requested_version="V3")
            assert prev_jump.valid is False
            assert any(e.code == "INVALID_POLICY_VERSION_TRANSITION" for e in prev_jump.errors)

            for bad_load in (v3_load, v4_load):
                with pytest.raises(PolicyConflictError) as exc_jump:
                    svc.activate_snapshot(
                        load_result=bad_load,
                        actor_user_id=admin_id,
                        expected_policy_revision=v1_rev,
                        expected_snapshot_fingerprint=bad_load.snapshot.snapshot_fingerprint,  # type: ignore[union-attr]
                    )
                assert exc_jump.value.error_code == "INVALID_POLICY_VERSION_TRANSITION"
                session.rollback()

            # Zero reconciliation deliveries created by rejected transitions
            assert LivePolicyRepository(session).list_reconciliation_deliveries_for_grievance(open_gid) == []

        # 2. Concurrent admin race from V1: one activates V2, the other tries V3 -> V3 MUST be rejected
        barrier = threading.Barrier(2)
        race_results: dict[str, str] = {}
        race_errors: list[Exception] = []
        lock = threading.Lock()

        def _try_activate(label: str, load_res):
            try:
                barrier.wait(timeout=10)
                with SessionLocal() as s:
                    try:
                        act, _ = LivePolicyAdminService(s).activate_snapshot(
                            load_result=load_res,
                            actor_user_id=admin_id,
                            expected_policy_revision=v1_rev,
                            expected_snapshot_fingerprint=load_res.snapshot.snapshot_fingerprint,
                        )
                        s.commit()
                        with lock:
                            race_results[label] = f"activated:{act.active_version}"
                    except PolicyConflictError as conflict:
                        s.rollback()
                        with lock:
                            race_results[label] = f"conflict:{conflict.error_code}"
            except Exception as exc:
                with lock:
                    race_errors.append(exc)

        t_v2 = threading.Thread(target=_try_activate, args=("v2", v2_load))
        t_v3 = threading.Thread(target=_try_activate, args=("v3", v3_load))
        t_v2.start()
        t_v3.start()
        t_v2.join(timeout=20)
        t_v3.join(timeout=20)

        assert not race_errors, f"Concurrent activation race errors: {race_errors}"
        assert race_results.get("v2") == "activated:V2"
        assert race_results.get("v3") in {
            "conflict:INVALID_POLICY_VERSION_TRANSITION",
            "conflict:STALE_POLICY_REVISION",
        }

        # 3. From V2: V2->V4 rejected, same V2 with different content rejected, identical V2 replays, V2->V3->V4 succeeds
        with SessionLocal() as session:
            v2_rev = DatabaseLivePolicyResolver(session).get_active_policy().policy_revision
            svc = LivePolicyAdminService(session)
            with pytest.raises(PolicyConflictError) as exc_24:
                svc.activate_snapshot(
                    load_result=v4_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=v2_rev,
                    expected_snapshot_fingerprint=v4_load.snapshot.snapshot_fingerprint,
                )
            assert exc_24.value.error_code == "INVALID_POLICY_VERSION_TRANSITION"
            session.rollback()

            # Mutated V2 content -> POLICY_VERSION_CONTENT_CONFLICT
            v2_mut = dict(packs["V2"])
            v2_mut["grievance_category_master.csv"] = v2_mut["grievance_category_master.csv"].replace(
                "Eligible,landmark", "MutatedNote,landmark", 1
            )
            v2_mut_load = load_policy_snapshot_from_zip(
                _make_synthetic_zip("V2", v2_mut), requested_version="V2", enforce_completeness=True
            )
            assert v2_mut_load.snapshot is not None
            with pytest.raises(PolicyConflictError) as exc_mut:
                svc.activate_snapshot(
                    load_result=v2_mut_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=v2_rev,
                    expected_snapshot_fingerprint=v2_mut_load.snapshot.snapshot_fingerprint,
                )
            assert exc_mut.value.error_code == "POLICY_VERSION_CONTENT_CONFLICT"
            session.rollback()

        # V2 -> V3 -> V4 succeeds; backward V4 -> V2 / V4 -> V3 rejected
        v4_rev = _activate_versions(SessionLocal, admin_id=admin_id, packs=packs, versions=("V3", "V4"))
        with SessionLocal() as session:
            svc = LivePolicyAdminService(session)
            for back_load in (v2_load, v3_load):
                with pytest.raises(PolicyConflictError) as exc_back:
                    svc.activate_snapshot(
                        load_result=back_load,
                        actor_user_id=admin_id,
                        expected_policy_revision=v4_rev,
                        expected_snapshot_fingerprint=back_load.snapshot.snapshot_fingerprint,  # type: ignore[union-attr]
                    )
                assert exc_back.value.error_code == "INVALID_POLICY_VERSION_TRANSITION"
                session.rollback()


# ---------------------------------------------------------------------------
# TEST 10: FIX-03 CLOSED grievance historical policy preservation & reopening
# ---------------------------------------------------------------------------


def test_pg_10_fix03_closed_grievance_historical_policy_and_reopening_preservation():
    from backend.app.schemas.auth import DepartmentMembershipSummary
    from backend.app.schemas.identity import DepartmentRole
    from backend.app.services.exceptions import GrievanceNotFoundError

    packs = _build_local_packs()
    sub_dt = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)

    with _isolated_disposable_db() as (_, SessionLocal):
        with SessionLocal() as session:
            admin_id = _seed_user(session, role="ADMIN")
            citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            other_citizen_id = _seed_user(session, role="CITIZEN", taluka="Nanded")
            staff_id = _seed_user(session, role="STAFF", taluka="Nanded")

            # Legacy V1 CLOSED grievance (no effective policy row!)
            legacy_closed_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="CLOSED", submitted_at=sub_dt
            )
            # Open grievance that will be closed under V2 (Scenario A)
            v2_closed_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            # Open grievance that stays open through V4
            open_gid = _insert_v1_grievance(
                session, citizen_id=citizen_id, status="SUBMITTED", submitted_at=sub_dt
            )
            session.commit()

        # Activate V2 -> v2_closed_gid and open_gid get V2 effective rows (D021, 4d, 2027-01-02)
        _activate_versions(SessionLocal, admin_id=admin_id, packs=packs, versions=("V2",))

        # Close v2_closed_gid while V2 is active
        with SessionLocal() as session:
            g_v2 = session.get(Grievance, v2_closed_gid)
            assert g_v2 is not None
            g_v2.status = "CLOSED"
            session.commit()

        # Activate V3 and V4
        _activate_versions(SessionLocal, admin_id=admin_id, packs=packs, versions=("V3", "V4"))

        citizen_ctx = AuthenticatedUserContext(
            user_id=citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        other_citizen_ctx = AuthenticatedUserContext(
            user_id=other_citizen_id,
            platform_role=PlatformRole.CITIZEN,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(),
        )
        staff_d001_ctx = AuthenticatedUserContext(
            user_id=staff_id,
            platform_role=PlatformRole.STAFF,
            is_active=True,
            taluka_name="Nanded",
            preferred_language=PreferredLanguage.ENGLISH,
            department_memberships=(
                DepartmentMembershipSummary(
                    department_id="D001", department_role=DepartmentRole.OFFICER
                ),
            ),
        )

        with SessionLocal() as session:
            resolver = DatabaseLivePolicyResolver(session)
            pol_svc = GrievancePolicyService(session)

            # 1. Scenario B: Legacy V1 CLOSED grievance stays V1 / D001 / 5d / 2027-01-03, ZERO follow-up, ZERO DB writes!
            eff_legacy = resolver.get_effective_policy_for_grievance(grievance_id=legacy_closed_gid)
            assert eff_legacy.policy_version == "V1"
            assert eff_legacy.effective_department_id == "D001"
            assert eff_legacy.effective_sla_days == 5
            assert eff_legacy.effective_deadline == sub_dt + timedelta(days=5)
            assert eff_legacy.original_deadline == sub_dt + timedelta(days=5)
            assert eff_legacy.requires_follow_up is False
            assert eff_legacy.missing_fields == ()
            assert eff_legacy.invalid_fields == ()
            assert eff_legacy.required_fields == ()
            assert LivePolicyRepository(session).get_effective_policy_row(legacy_closed_gid) is None

            # Citizen & authorized D001 staff can inspect; other citizen is denied!
            c_view = pol_svc.get_grievance_policy(citizen_ctx, legacy_closed_gid)
            assert c_view.policy_version == "V1" and c_view.department_id == "D001"
            s_view = pol_svc.get_grievance_policy(staff_d001_ctx, legacy_closed_gid)
            assert s_view.policy_version == "V1" and s_view.department_id == "D001"
            with pytest.raises(GrievanceNotFoundError):
                pol_svc.get_grievance_policy(other_citizen_ctx, legacy_closed_gid)

            # 2. Scenario A: V2-closed grievance preserves V2 (D021, 4d, 2027-01-02, V2 fields only, NO V3/V4 fields!)
            eff_v2_closed = resolver.get_effective_policy_for_grievance(grievance_id=v2_closed_gid)
            assert eff_v2_closed.policy_version == "V2"
            assert eff_v2_closed.effective_department_id == "D021"
            assert eff_v2_closed.effective_sla_days == 4
            assert eff_v2_closed.effective_deadline == sub_dt + timedelta(days=4)
            assert eff_v2_closed.requires_follow_up is False
            assert eff_v2_closed.missing_fields == ()
            assert [f.field_id for f in eff_v2_closed.required_fields] == ["landmark"]

            # 3. Open grievance continues receiving active V4 (D021, 3d, 2027-01-01, 12|6)
            eff_open = resolver.get_effective_policy_for_grievance(grievance_id=open_gid)
            assert eff_open.policy_version == "V4"
            assert eff_open.effective_department_id == "D021"
            assert eff_open.effective_sla_days == 3
            assert eff_open.effective_deadline == sub_dt + timedelta(days=3)

            # 4. Authorized reopening of v2_closed_gid re-evaluates under active V4 while preserving original history
            g_reopen = session.get(Grievance, v2_closed_gid)
            assert g_reopen is not None
            g_reopen.status = "REOPENED"
            session.flush()
            eff_reopened = resolver.get_effective_policy_for_grievance(grievance_id=v2_closed_gid)
            assert eff_reopened.policy_version == "V4"
            assert eff_reopened.effective_sla_days == 3
            assert eff_reopened.original_submitted_at == sub_dt
            assert eff_reopened.original_deadline == sub_dt + timedelta(days=5)
