"""Isolated PostgreSQL 17 integration & fault-injection tests for Extension 01 (Migration 013)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from backend.app.models.grievance import Grievance
from backend.app.models.live_policy import (
    GrievanceEffectivePolicy,
    GrievancePolicyHistory,
    PolicyActivationEvent,
    PolicyVersion,
)
from backend.app.policies.live import EvidenceMode, GrievancePolicyChangedEvent
from backend.app.policies.live.loader import load_policy_snapshot_from_zip
from backend.app.repositories.live_policy import LivePolicyRepository
from backend.app.schemas.auth import AuthenticatedUserContext
from backend.app.schemas.identity import PlatformRole, PreferredLanguage
from backend.app.schemas.live_policy import GrievanceAnswersPatchRequest
from backend.app.services.exceptions import (
    GrievanceVersionConflictError,
    PolicyConflictError,
    PolicyValidationError,
)
from backend.app.services.live_policy import (
    DatabaseLivePolicyResolver,
    GrievancePolicyService,
    LivePolicyAdminService,
)
from scripts.verify_live_policy import _make_synthetic_zip, _synthetic_v2_v4_csvs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_INTEGRATION_TESTS", "").strip().lower() != "true",
        reason="PostgreSQL 17 integration tests require RUN_DB_INTEGRATION_TESTS=true",
    ),
]


def _disposable_engine():
    url = os.environ["TEST_DATABASE_URL"]
    if "127.0.0.1" not in url and "localhost" not in url:
        raise RuntimeError("Refusing to run E01 integration tests against non-local database.")
    return create_engine(url, pool_pre_ping=True)


def _seed_test_users_and_grievance(session, *, category_id="C001", taluka="Nanded", status="SUBMITTED"):
    admin_id = uuid4()
    citizen_id = uuid4()
    for uid, role in ((admin_id, "ADMIN"), (citizen_id, "CITIZEN")):
        session.execute(
            text(
                "INSERT INTO auth.users (id, email) VALUES (:id, :email) ON CONFLICT (id) DO NOTHING"
            ),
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

    gid = uuid4()
    submitted_at = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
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
                'en', :cat, 'D001', :taluka, :status, 'HIGH', 5, :due, false, false, true, 'WEB', :sub
            )
            """
        ),
        {
            "id": gid,
            "trk": trk,
            "cid": citizen_id,
            "cat": category_id,
            "taluka": taluka,
            "status": status,
            "due": sla_due_at,
            "sub": submitted_at,
        },
    )
    session.flush()
    return admin_id, citizen_id, gid


def test_pg_migration_013_rls_append_only_and_v1_to_v4_live_activation_lifecycle():
    engine = _disposable_engine()
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    packs = _synthetic_v2_v4_csvs()

    try:
        with SessionLocal() as session:
            admin_id, citizen_id, open_gid = _seed_test_users_and_grievance(
                session, category_id="C001", taluka="Nanded", status="SUBMITTED"
            )
            _, _, closed_gid = _seed_test_users_and_grievance(
                session, category_id="C001", taluka="Nanded", status="CLOSED"
            )
            session.commit()

        # 1. Verify initial V1 state
        with SessionLocal() as session:
            resolver = DatabaseLivePolicyResolver(session)
            active_v1 = resolver.get_active_policy()
            assert active_v1.policy_version == "V1"
            v1_rev = active_v1.policy_revision

        # 2. Preview V2 (must NOT mutate DB)
        v2_zip = _make_synthetic_zip("V2", packs["V2"])
        with SessionLocal() as session:
            preview = LivePolicyAdminService(session).preview_archive(
                zip_bytes=v2_zip, requested_version="V2"
            )
            assert preview.valid is True
            assert preview.routing_changes >= 1
            assert preview.snapshot_fingerprint is not None
            v2_fp = preview.snapshot_fingerprint
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V1"

        # 3. Stale revision & tampered fingerprint must fail with 409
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

        # 4. Activate V2 atomically + verify open grievance rerouted D001->D021 while CLOSED untouched!
        hook_events: list[GrievancePolicyChangedEvent] = []

        class _Hook:
            def on_grievance_policy_changed(self, ev: GrievancePolicyChangedEvent) -> None:
                hook_events.append(ev)

        with SessionLocal() as session:
            svc = LivePolicyAdminService(session, hooks=(_Hook(),))
            act_v2, events_v2 = svc.activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=v1_rev,
                expected_snapshot_fingerprint=v2_fp,
            )
            session.commit()
            svc.dispatch_post_commit_hooks(events_v2)

        assert act_v2.activated is True and act_v2.idempotent_replay is False
        assert act_v2.active_version == "V2"
        assert len(hook_events) >= 1

        with SessionLocal() as session:
            open_g = session.get(Grievance, open_gid)
            closed_g = session.get(Grievance, closed_gid)
            assert open_g is not None and closed_g is not None
            assert open_g.department_id == "D021"
            assert open_g.sla_days == 5  # Original immutable 006 snapshot preserved!
            assert closed_g.department_id == "D001"  # Closed case untouched!

            eff_v2 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=open_gid
            )
            assert eff_v2.effective_department_id == "D021"
            assert eff_v2.effective_sla_days == 4
            assert eff_v2.missing_fields == ("landmark",)

        # 5. Repeat identical V2 activation -> idempotent replay, ZERO duplicate events!
        with SessionLocal() as session:
            svc = LivePolicyAdminService(session)
            replay, replay_events = svc.activate_snapshot(
                load_result=v2_load,
                actor_user_id=admin_id,
                expected_policy_revision=act_v2.policy_revision,
                expected_snapshot_fingerprint=v2_fp,
            )
            session.commit()
            assert replay.idempotent_replay is True
            assert replay_events == []

        # 6. Invalid V3 snapshot leaves V2 active!
        bad_v3_files = dict(packs["V3"])
        bad_v3_files["grievance_category_master.csv"] = bad_v3_files["grievance_category_master.csv"].replace(
            "D021", "D999", 1
        )
        bad_v3_load = load_policy_snapshot_from_zip(
            _make_synthetic_zip("V3", bad_v3_files), requested_version="V3"
        )
        with SessionLocal() as session:
            with pytest.raises(PolicyValidationError):
                LivePolicyAdminService(session).activate_snapshot(
                    load_result=bad_v3_load,
                    actor_user_id=admin_id,
                    expected_policy_revision=act_v2.policy_revision,
                    expected_snapshot_fingerprint="a" * 64,
                )
            session.rollback()
            assert DatabaseLivePolicyResolver(session).get_active_policy().policy_version == "V2"

        # 7. Patch partial answer (landmark) -> optimistic concurrency check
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
                        expected_version=cur_ver + 99,
                        answers={"landmark": "Bus Stand"},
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
            assert patched.submitted_answers == {"landmark": "Bus Stand"}

        # 8. Activate V3 & V4 sequentially -> verify V4 escalation_hours 12|6 & evidence before_after
        prev_rev = act_v2.policy_revision
        for ver in ("V3", "V4"):
            z = _make_synthetic_zip(ver, packs[ver])
            ld = load_policy_snapshot_from_zip(z, requested_version=ver)
            assert ld.valid and ld.snapshot is not None
            with SessionLocal() as session:
                act, _ = LivePolicyAdminService(session).activate_snapshot(
                    load_result=ld,
                    actor_user_id=admin_id,
                    expected_policy_revision=prev_rev,
                    expected_snapshot_fingerprint=ld.snapshot.snapshot_fingerprint,
                )
                session.commit()
                prev_rev = act.policy_revision

        with SessionLocal() as session:
            eff_v4 = DatabaseLivePolicyResolver(session).get_effective_policy_for_grievance(
                grievance_id=open_gid
            )
            assert eff_v4.policy_version == "V4"
            assert eff_v4.effective_sla_days == 3
            assert eff_v4.evidence_mode is EvidenceMode.BEFORE_AFTER
            assert eff_v4.escalation_hours_str == "12|6"
            # Prior valid landmark answer preserved; only newly added V3/V4 fields missing!
            assert eff_v4.missing_fields == ("access_blocked", "days_seen")

            # 9. Verify append-only audit triggers reject UPDATE/DELETE on policy_activation_events & grievance_policy_history
            with pytest.raises(DBAPIError):
                session.execute(text("DELETE FROM app.policy_activation_events"))
            session.rollback()

            with pytest.raises(DBAPIError):
                session.execute(text("DELETE FROM app.grievance_policy_history"))
            session.rollback()
    finally:
        engine.dispose()
