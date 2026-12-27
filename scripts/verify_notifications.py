"""Mandatory Phase 6.2 verifier covering offline, disposable PG17, and opted-in hosted checks."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.app.automation.dispatcher import NotificationDispatcher
from backend.app.automation.events import DeliveryEvent, signature
from backend.app.automation.sla_monitor import ScheduledSlaMonitor
from backend.app.core.config import Settings
from backend.app.intelligence.prediction.deadline import Alert, assess
from backend.app.main import app
from backend.app.repositories.notification import NotificationRepository
from backend.app.schemas.notification import can_transition_delivery_status
from backend.app.services.exceptions import GrievanceApplicationError
from backend.app.services.notification_callbacks import (
    NotificationCallbackService,
    compute_retry_delay_seconds,
)
from backend.app.services.notification_outbox import NotificationOutboxService
from backend.tests.notification_db_support import (
    MIGRATION_010_PATH,
    NOTIFY_RUNTIME_PASSWORD,
    NOTIFY_RUNTIME_ROLE,
    ROLLBACK_010_PATH,
    VERIFICATION_6_2_SQL_PATH,
    build_role_database_url,
    cleanup_isolated_grievance_database,
    collect_phase6_2_table_fingerprints,
    provision_isolated_phase6_2_database,
    validate_disposable_grievance_bootstrap,
)

VERIFIER_CITIZEN_ID = uuid.UUID("5b000000-0000-4000-8000-000000000001")

OFFLINE_MANDATORY_CHECKS: frozenset[str] = frozenset(
    {
        "configuration_flags_and_distinct_secrets",
        "notification_migration_010_sql_contract",
        "outbox_delivery_event_contract",
        "delivery_state_monotonicity",
        "callback_authentication_fail_closed",
        "idempotency_and_action_key_uniqueness",
        "retry_backoff_determinism",
        "sla_monitoring_alert_threshold",
        "transaction_rollback_contract",
        "security_no_external_secrets_logged",
        "privacy_zero_pii_payload_fields",
    }
)

DOCKER_MANDATORY_CHECKS: frozenset[str] = frozenset(
    {
        "database_connection_and_pg17",
        "notification_schema_in_app_only",
        "outbox_integrity_and_unique_constraints",
        "delivery_state_monotonic_trigger",
        "callback_authentication_and_replay_db",
        "idempotency_across_transactions",
        "retry_lease_and_backoff_persistence",
        "sla_monitoring_atomic_claim_and_outbox",
        "transaction_safety_rollback_atomicity",
        "security_rls_and_revoked_client_privileges",
        "privacy_no_pii_columns_or_secrets",
        "database_preservation",
    }
)

HOSTED_MANDATORY_CHECKS: frozenset[str] = frozenset(
    {
        "hosted_opt_in_verified",
        "hosted_db_connection",
        "hosted_read_only_transaction",
        "hosted_notification_schema_present",
        "hosted_security_rls_and_revoked_privileges",
    }
)

_REQUIRED_TABLES = (
    "notification_outbox",
    "notification_deliveries",
    "notification_delivery_attempts",
    "notification_callback_receipts",
    "sla_alert_claims",
)

_REQUIRED_INDEXES = (
    "notification_outbox_grievance_created_idx",
    "notification_deliveries_due_dispatch_idx",
    "notification_deliveries_expired_lease_idx",
    "notification_deliveries_awaiting_cb_idx",
    "notification_deliveries_outbox_idx",
    "notification_delivery_attempts_delivery_idx",
    "notification_callback_receipts_delivery_idx",
    "sla_alert_claims_outbox_idx",
)


def _sanitized_error(exc: Exception) -> str:
    return type(exc).__name__


def _signed_callback_bytes(
    *,
    delivery_id: str,
    status: str,
    secret: str,
    timestamp: int,
    replay: bool = False,
) -> bytes:
    inner = json.dumps(
        {"delivery_id": delivery_id, "status": status, "replay": replay},
        separators=(",", ":"),
    )
    sig = signature(inner.encode("utf-8"), timestamp, secret)
    return json.dumps(
        {"payload": inner, "timestamp": timestamp, "signature": sig},
        separators=(",", ":"),
    ).encode("utf-8")


def verify_notification_db_contract(
    engine: Engine,
    *,
    prefix: str = "",
) -> dict[str, str]:
    """Verify Migration 010 schema placement, indexes, monotonic trigger, RLS, and privileges."""
    results: dict[str, str] = {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        app_tables = set(
            conn.execute(
                text(
                    "SELECT c.relname FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'app' AND c.relname IN :tbls AND c.relkind IN ('r','p')"
                ).bindparams(bindparam("tbls", expanding=True)),
                {"tbls": list(_REQUIRED_TABLES)},
            ).scalars()
        )
        pub_tables = set(
            conn.execute(
                text(
                    "SELECT c.relname FROM pg_catalog.pg_class AS c "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname IN :tbls"
                ).bindparams(bindparam("tbls", expanding=True)),
                {"tbls": list(_REQUIRED_TABLES)},
            ).scalars()
        )
        ready_indexes = set(
            conn.execute(
                text(
                    "SELECT idx.relname "
                    "FROM pg_catalog.pg_class AS idx "
                    "JOIN pg_catalog.pg_index AS i ON i.indexrelid = idx.oid "
                    "JOIN pg_catalog.pg_namespace AS n ON n.oid = idx.relnamespace "
                    "WHERE n.nspname = 'app' AND idx.relname IN :idxs "
                    "AND i.indisvalid AND i.indisready"
                ).bindparams(bindparam("idxs", expanding=True)),
                {"idxs": list(_REQUIRED_INDEXES)},
            ).scalars()
        )
        trig_ok = bool(
            conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_catalog.pg_trigger tg "
                    "JOIN pg_catalog.pg_proc p ON p.oid = tg.tgfoid "
                    "WHERE tg.tgrelid = pg_catalog.to_regclass('app.notification_deliveries') "
                    "AND tg.tgname = 'trg_notification_delivery_monotonic' "
                    "AND NOT tg.tgisinternal AND tg.tgenabled <> 'D' "
                    "AND NOT p.prosecdef"
                    ")"
                )
            ).scalar_one()
        )
        schema_ok = (
            app_tables == set(_REQUIRED_TABLES)
            and not pub_tables
            and ready_indexes == set(_REQUIRED_INDEXES)
            and trig_ok
        )
        results[f"{prefix}notification_schema_in_app_only"] = "PASS" if schema_ok else "FAIL"

        rls_rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity "
                "FROM pg_catalog.pg_class AS c "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'app' AND c.relname IN :tbls"
            ).bindparams(bindparam("tbls", expanding=True)),
            {"tbls": list(_REQUIRED_TABLES)},
        ).all()
        rls_ok = len(rls_rows) == len(_REQUIRED_TABLES) and all(bool(r[1]) for r in rls_rows)

        bad_privs = conn.execute(
            text(
                "SELECT COUNT(*) FROM ("
                "SELECT 1 FROM information_schema.table_privileges "
                "WHERE table_schema = 'app' AND table_name IN :tbls "
                "AND grantee IN ('PUBLIC', 'anon', 'authenticated') "
                "UNION ALL "
                "SELECT 1 FROM information_schema.column_privileges "
                "WHERE table_schema = 'app' AND table_name IN :tbls "
                "AND grantee IN ('PUBLIC', 'anon', 'authenticated') "
                "UNION ALL "
                "SELECT 1 FROM information_schema.routine_privileges "
                "WHERE routine_schema = 'app' AND routine_name = 'enforce_notification_delivery_monotonic' "
                "AND grantee IN ('PUBLIC', 'anon', 'authenticated')"
                ") AS q"
            ).bindparams(bindparam("tbls", expanding=True)),
            {"tbls": list(_REQUIRED_TABLES)},
        ).scalar_one()

        bad_effective_tbl = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) "
                    "FROM pg_catalog.pg_roles AS r "
                    "CROSS JOIN ("
                    "    SELECT unnest(ARRAY["
                    "        'notification_outbox',"
                    "        'notification_deliveries',"
                    "        'notification_delivery_attempts',"
                    "        'notification_callback_receipts',"
                    "        'sla_alert_claims'"
                    "    ]) AS tbl"
                    ") AS t "
                    "JOIN pg_catalog.pg_namespace AS n ON n.nspname = 'app' "
                    "LEFT JOIN pg_catalog.pg_class AS c "
                    "  ON c.relnamespace = n.oid AND c.relname = t.tbl AND c.relkind IN ('r', 'p') "
                    "WHERE r.rolname IN ('anon', 'authenticated') "
                    "  AND ("
                    "    c.oid IS NULL "
                    "    OR pg_catalog.has_table_privilege(r.rolname, c.oid, 'SELECT,INSERT,UPDATE,DELETE') "
                    "    OR pg_catalog.has_any_column_privilege(r.rolname, c.oid, 'SELECT,INSERT,UPDATE')"
                    "  )"
                )
            ).scalar_one()
        )
        fn_oid = conn.execute(
            text(
                "SELECT p.oid "
                "FROM pg_catalog.pg_proc AS p "
                "JOIN pg_catalog.pg_namespace AS pn ON pn.oid = p.pronamespace "
                "WHERE pn.nspname = 'app' "
                "  AND p.proname = 'enforce_notification_delivery_monotonic' "
                "  AND p.pronargs = 0 "
                "LIMIT 1"
            )
        ).scalar_one_or_none()
        if fn_oid is None:
            bad_effective_fn = 1
        else:
            bad_effective_fn = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM pg_catalog.pg_roles AS r "
                        "WHERE r.rolname IN ('anon', 'authenticated') "
                        "  AND pg_catalog.has_function_privilege(r.rolname, :fn_oid, 'EXECUTE')"
                    ),
                    {"fn_oid": fn_oid},
                ).scalar_one()
            )

        bad_policies = conn.execute(
            text(
                "SELECT COUNT(*) FROM pg_catalog.pg_policies AS p "
                "WHERE p.schemaname = 'app' AND p.tablename IN :tbls "
                "AND p.roles && ARRAY['public', 'anon', 'authenticated']::name[]"
            ).bindparams(bindparam("tbls", expanding=True)),
            {"tbls": list(_REQUIRED_TABLES)},
        ).scalar_one()
        results[f"{prefix}security_rls_and_revoked_client_privileges"] = (
            "PASS"
            if (
                app_tables == set(_REQUIRED_TABLES)
                and fn_oid is not None
                and rls_ok
                and bad_privs == 0
                and bad_effective_tbl == 0
                and bad_effective_fn == 0
                and bad_policies == 0
            )
            else "FAIL"
        )
        conn.rollback()
    return results


def _run_offline_checks() -> dict[str, str]:
    results: dict[str, str] = {}

    cfg_ok = True
    try:
        defaults = Settings(_env_file=None)
        if defaults.notifications_enabled or defaults.notification_dispatcher_enabled or defaults.sla_monitor_enabled:
            cfg_ok = False
        try:
            Settings(
                _env_file=None,
                n8n_event_secret="same-secret",
                n8n_callback_secret="same-secret",
            )
            cfg_ok = False
        except ValueError:
            pass
    except Exception:
        cfg_ok = False
    results["configuration_flags_and_distinct_secrets"] = "PASS" if cfg_ok else "FAIL"

    mig_text = MIGRATION_010_PATH.read_text(encoding="utf-8") if MIGRATION_010_PATH.exists() else ""
    rb_text = ROLLBACK_010_PATH.read_text(encoding="utf-8") if ROLLBACK_010_PATH.exists() else ""
    ver_text = VERIFICATION_6_2_SQL_PATH.read_text(encoding="utf-8") if VERIFICATION_6_2_SQL_PATH.exists() else ""
    sql_ok = (
        all(f"app.{t}" in mig_text for t in _REQUIRED_TABLES)
        and "ENABLE ROW LEVEL SECURITY" in mig_text
        and "app.allow_notification_rollback" in rb_text
        and "LOCK TABLE" in rb_text
        and "BEGIN TRANSACTION READ ONLY;" in ver_text
    )
    results["notification_migration_010_sql_contract"] = "PASS" if sql_ok else "FAIL"

    evt = DeliveryEvent(
        event_id="evt-verify-001",
        action_key="reg:verify:citizen-demo",
        delivery_id="dlv-verify-001",
        trace_id="trc-verify-001",
        alias="citizen-demo",
        locale="mr",
        template="grievance_registered",
        channel="email",
    )
    raw = evt.model_dump_json()
    sig1 = signature(raw.encode("utf-8"), 1780000000, "evt-secret")
    results["outbox_delivery_event_contract"] = "PASS" if len(sig1) == 64 else "FAIL"
    results["privacy_zero_pii_payload_fields"] = (
        "PASS"
        if set(json.loads(raw).keys())
        == {"event_id", "action_key", "delivery_id", "trace_id", "alias", "locale", "template", "channel"}
        else "FAIL"
    )

    results["delivery_state_monotonicity"] = (
        "PASS"
        if (
            can_transition_delivery_status("FAILED", "DELIVERED")
            and not can_transition_delivery_status("DELIVERED", "FAILED")
            and not can_transition_delivery_status("DELIVERED", "RETRY_PENDING")
        )
        else "FAIL"
    )

    schema = app.openapi()
    cb_registered = "/api/v1/callbacks/n8n" in schema.get("paths", {})
    with TestClient(app) as client:
        unconf_resp = client.post(
            "/api/v1/callbacks/n8n",
            json={"payload": "{}", "timestamp": 1, "signature": "a" * 64},
        )
        cb_fail_closed = cb_registered and unconf_resp.status_code == 503
    results["callback_authentication_fail_closed"] = "PASS" if cb_fail_closed else "FAIL"

    d1 = compute_retry_delay_seconds(1, base_seconds=30, max_seconds=1800, rng=lambda: 0.5)
    d2 = compute_retry_delay_seconds(3, base_seconds=30, max_seconds=1800, rng=lambda: 0.5)
    results["retry_backoff_determinism"] = "PASS" if d2 > d1 else "FAIL"

    sub = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    res_sla = assess(sub, 3, datetime(2026, 4, 4, 5, 0, tzinfo=UTC))
    results["sla_monitoring_alert_threshold"] = "PASS" if res_sla.alert == Alert.WARNING else "FAIL"

    results["idempotency_and_action_key_uniqueness"] = (
        "PASS"
        if ("UNIQUE (action_key)" in mig_text or "notification_outbox_action_key_key" in mig_text)
        and ("UNIQUE (outbox_id, channel)" in mig_text or "notification_deliveries_outbox_channel_key" in mig_text)
        else "FAIL"
    )
    results["transaction_rollback_contract"] = (
        "PASS"
        if "SAVEPOINT" not in mig_text
        and "begin_nested" in Path("backend/app/repositories/notification.py").read_text(encoding="utf-8")
        else "FAIL"
    )
    results["security_no_external_secrets_logged"] = (
        "PASS"
        if "n8n_event_secret" not in repr(Settings(_env_file=None, n8n_event_secret="top-secret"))
        and "top-secret" not in repr(Settings(_env_file=None, n8n_event_secret="top-secret"))
        else "FAIL"
    )
    return results


def _sqlstate(exc: Exception) -> str | None:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None)


def _run_docker_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    bootstrap = validate_disposable_grievance_bootstrap()
    try:
        with bootstrap.engine.connect() as conn:
            pg_ver = int(conn.execute(text("SHOW server_version_num")).scalar_one())
        results["database_connection_and_pg17"] = "PASS" if pg_ver >= 170000 else "FAIL"
    except Exception:
        results["database_connection_and_pg17"] = "FAIL"
        bootstrap.engine.dispose()
        return results

    isolated = None
    created_outbox_ids: list[uuid.UUID] = []
    created_grievance_ids: list[uuid.UUID] = []
    pre_outbox_ids: list[uuid.UUID] = []
    rt_engine = None
    primary_exc: BaseException | None = None
    try:
        isolated = provision_isolated_phase6_2_database(bootstrap)
        # Ensure synthetic citizen exists via auth.users (Migration 004 trigger provisions app.profiles)
        with isolated.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO auth.users (id, email, raw_user_meta_data) "
                    "VALUES (:cid, 'verify.notifications.citizen@example.invalid', CAST(:meta AS jsonb)) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {
                    "cid": VERIFIER_CITIZEN_ID,
                    "meta": json.dumps(
                        {
                            "preferred_language": "mr",
                            "taluka_name": "Hadgaon",
                            "display_name": "Verifier Citizen",
                        }
                    ),
                },
            )
            profile_ok = conn.execute(
                text("SELECT 1 FROM app.profiles WHERE id = :cid"),
                {"cid": VERIFIER_CITIZEN_ID},
            ).scalar_one_or_none()
            if profile_ok is None:
                raise RuntimeError("Auto-provisioned citizen profile missing for notification verifier.")

        with isolated.engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            before_c, before_d = collect_phase6_2_table_fingerprints(conn)
            pre_outbox_ids = list(
                conn.execute(text("SELECT id FROM app.notification_outbox")).scalars()
            )
            conn.rollback()

        contract = verify_notification_db_contract(isolated.engine)
        results["notification_schema_in_app_only"] = contract["notification_schema_in_app_only"]
        results["security_rls_and_revoked_client_privileges"] = contract["security_rls_and_revoked_client_privileges"]

        rt_url = build_role_database_url(
            isolated.url, username=NOTIFY_RUNTIME_ROLE, password=NOTIFY_RUNTIME_PASSWORD
        )
        rt_engine = create_engine(rt_url, pool_pre_ping=True)
        SessionLocal = sessionmaker(bind=rt_engine, expire_on_commit=False)

        evt_secret = "verify-evt-secret-0123456789abcdef"
        cb_secret = "verify-cb-secret-0123456789abcdef"
        rt_settings = Settings(
            _env_file=None,
            notifications_enabled=True,
            notification_dispatcher_enabled=True,
            sla_monitor_enabled=True,
            n8n_base_url="http://127.0.0.1:5678",
            n8n_event_secret=evt_secret,
            n8n_callback_secret=cb_secret,
            n8n_webhook_header_value="verify-hdr-secret-value",
            notification_channels=["email"],
        )

        # 1. Unique/FK/CHECK integrity + monotonic trigger checks
        with rt_engine.begin() as conn:
            oid1 = uuid.uuid4()
            eid1 = f"evt-v-{uuid.uuid4().hex[:10]}"
            ak1 = f"ak:v:{uuid.uuid4().hex[:10]}"
            dlv1 = f"dlv-v-{uuid.uuid4().hex[:10]}"
            conn.execute(
                text(
                    "INSERT INTO app.notification_outbox "
                    "(id, event_id, action_key, event_type, recipient_alias, preferred_language, template, trace_id) "
                    "VALUES (:oid, :eid, :ak, 'GRIEVANCE_REGISTERED', 'citizen-demo', 'mr', 'grievance_registered', 'trc-v1')"
                ),
                {"oid": oid1, "eid": eid1, "ak": ak1},
            )
            conn.execute(
                text(
                    "INSERT INTO app.notification_deliveries "
                    "(delivery_id, outbox_id, channel, canonical_payload, payload_hash, status, delivered_at) "
                    "VALUES (:did, :oid, 'email', :payload, :ph, 'DELIVERED', now())"
                ),
                {"did": dlv1, "oid": oid1, "payload": json.dumps({}), "ph": "a" * 64},
            )

            dup_ak_blocked = False
            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "INSERT INTO app.notification_outbox "
                            "(event_id, action_key, event_type, recipient_alias, preferred_language, template, trace_id) "
                            "VALUES (:eid2, :ak, 'GRIEVANCE_REGISTERED', 'citizen-demo', 'mr', 'grievance_registered', 'trc-v2')"
                        ),
                        {"eid2": f"evt-v2-{uuid.uuid4().hex[:10]}", "ak": ak1},
                    )
            except IntegrityError:
                dup_ak_blocked = True

            dup_chan_blocked = False
            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "INSERT INTO app.notification_deliveries "
                            "(delivery_id, outbox_id, channel, canonical_payload, payload_hash) "
                            "VALUES (:did2, :oid, 'email', :payload, :ph)"
                        ),
                        {"did2": f"dlv-v2-{uuid.uuid4().hex[:10]}", "oid": oid1, "payload": json.dumps({}), "ph": "a" * 64},
                    )
            except IntegrityError:
                dup_chan_blocked = True
            results["outbox_integrity_and_unique_constraints"] = (
                "PASS" if (dup_ak_blocked and dup_chan_blocked) else "FAIL"
            )

            mono_regress_blocked = False
            mono_del_at_blocked = False
            mono_payload_blocked = False
            try:
                with conn.begin_nested():
                    conn.execute(
                        text("UPDATE app.notification_deliveries SET status='FAILED', delivered_at=NULL WHERE delivery_id=:did"),
                        {"did": dlv1},
                    )
            except DBAPIError as exc:
                mono_regress_blocked = _sqlstate(exc) == "P0001"
            try:
                with conn.begin_nested():
                    conn.execute(
                        text("UPDATE app.notification_deliveries SET delivered_at = delivered_at - interval '5 minutes' WHERE delivery_id=:did"),
                        {"did": dlv1},
                    )
            except DBAPIError as exc:
                mono_del_at_blocked = _sqlstate(exc) == "P0001"
            try:
                with conn.begin_nested():
                    conn.execute(
                        text("UPDATE app.notification_deliveries SET canonical_payload = :payload WHERE delivery_id = :did"),
                        {"payload": json.dumps({"tampered": True}), "did": dlv1},
                    )
            except DBAPIError as exc:
                mono_payload_blocked = _sqlstate(exc) == "P0001"

            results["delivery_state_monotonic_trigger"] = (
                "PASS" if (mono_regress_blocked and mono_del_at_blocked and mono_payload_blocked) else "FAIL"
            )
            conn.rollback()

        # 2. Cross-transaction outbox idempotency
        ak_tx = f"ak:tx:{uuid.uuid4().hex[:12]}"
        with SessionLocal() as s1:
            ob1 = NotificationOutboxService(s1, enabled=True, settings=rt_settings).enqueue_intent(
                action_key=ak_tx,
                grievance_id=None,
                source_event_id=None,
                event_type="GRIEVANCE_REGISTERED",
                recipient_alias="citizen-demo",
                preferred_language="mr",
                template="grievance_registered",
                is_sensitive_masked=False,
            )
            assert ob1 is not None
            created_outbox_ids.append(ob1.id)
            dlv_tx_id = s1.execute(
                text("SELECT delivery_id FROM app.notification_deliveries WHERE outbox_id = :oid"),
                {"oid": ob1.id},
            ).scalar_one()
            s1.commit()
        with SessionLocal() as s2:
            ob2 = NotificationOutboxService(s2, enabled=True, settings=rt_settings).enqueue_intent(
                action_key=ak_tx,
                grievance_id=None,
                source_event_id=None,
                event_type="GRIEVANCE_REGISTERED",
                recipient_alias="citizen-demo",
                preferred_language="mr",
                template="grievance_registered",
                is_sensitive_masked=False,
            )
            s2.commit()
        with rt_engine.connect() as conn:
            ob_cnt = conn.execute(
                text("SELECT COUNT(*) FROM app.notification_outbox WHERE action_key = :ak"),
                {"ak": ak_tx},
            ).scalar_one()
            dlv_cnt = conn.execute(
                text("SELECT COUNT(*) FROM app.notification_deliveries WHERE outbox_id = :oid"),
                {"oid": created_outbox_ids[-1]},
            ).scalar_one()
        results["idempotency_across_transactions"] = (
            "PASS" if (ob2 is not None and ob2.id == created_outbox_ids[-1] and ob_cnt == 1 and dlv_cnt == 1) else "FAIL"
        )

        # 3. Callback authentication, undispatched guard, delivery, replay, and stale failure resistance
        cb_now = datetime.now(UTC)
        with SessionLocal() as s_cb:
            cb_svc = NotificationCallbackService(
                NotificationRepository(s_cb),
                settings=rt_settings,
                clock=lambda: cb_now,
                rng=lambda: 0.5,
            )
            undispatched_rejected = False
            try:
                cb_svc.process_raw_callback(
                    _signed_callback_bytes(
                        delivery_id=dlv_tx_id,
                        status="delivered",
                        secret=cb_secret,
                        timestamp=int(cb_now.timestamp()),
                    )
                )
            except GrievanceApplicationError as exc:
                undispatched_rejected = exc.status_code == 409

            bad_sig_rejected = False
            try:
                cb_svc.process_raw_callback(
                    _signed_callback_bytes(
                        delivery_id=dlv_tx_id,
                        status="delivered",
                        secret="wrong-secret",
                        timestamp=int(cb_now.timestamp()),
                    )
                )
            except GrievanceApplicationError as exc:
                bad_sig_rejected = exc.status_code == 401

        # 4. Real dispatcher retry & expired lease recovery -> then valid callback delivery + replay
        mock_status = {"code": 503}

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(mock_status["code"])

        transport = httpx.MockTransport(_handler)
        with httpx.Client(transport=transport) as mock_client:
            disp_retry = NotificationDispatcher(
                SessionLocal,
                settings=rt_settings,
                http_client=mock_client,
                clock=lambda: cb_now,
                rng=lambda: 0.5,
            ).run_once()

            # Fast-forward lease expiry on a simulated active lease and run Worker B recovery + 200 OK
            with isolated.engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE app.notification_deliveries "
                        "SET status = 'PROCESSING', lease_owner = 'crashed-worker', "
                        "lease_expires_at = :exp, next_attempt_at = NULL "
                        "WHERE delivery_id = :did"
                    ),
                    {"exp": cb_now - timedelta(seconds=10), "did": dlv_tx_id},
                )
            mock_status["code"] = 200
            disp_recover = NotificationDispatcher(
                SessionLocal,
                settings=rt_settings,
                http_client=mock_client,
                clock=lambda: cb_now + timedelta(seconds=1),
                rng=lambda: 0.5,
            ).run_once()

        with rt_engine.connect() as conn:
            dlv_row = conn.execute(
                text(
                    "SELECT status, attempt_count, lease_owner "
                    "FROM app.notification_deliveries WHERE delivery_id = :did"
                ),
                {"did": dlv_tx_id},
            ).mappings().one()
        results["retry_lease_and_backoff_persistence"] = (
            "PASS"
            if (
                disp_retry.retried == 1
                and disp_recover.recovered_leases == 1
                and disp_recover.awaiting_callback == 1
                and dlv_row["status"] == "AWAITING_CALLBACK"
                and dlv_row["attempt_count"] == 2
                and dlv_row["lease_owner"] is None
            )
            else "FAIL"
        )

        cb_apply_now = cb_now + timedelta(seconds=2)
        with SessionLocal() as s_cb2:
            cb_svc2 = NotificationCallbackService(
                NotificationRepository(s_cb2),
                settings=rt_settings,
                clock=lambda: cb_apply_now,
                rng=lambda: 0.5,
            )
            ack1 = cb_svc2.process_raw_callback(
                _signed_callback_bytes(
                    delivery_id=dlv_tx_id,
                    status="delivered",
                    secret=cb_secret,
                    timestamp=int(cb_apply_now.timestamp()),
                )
            )
            ack_dup = cb_svc2.process_raw_callback(
                _signed_callback_bytes(
                    delivery_id=dlv_tx_id,
                    status="delivered",
                    secret=cb_secret,
                    timestamp=int(cb_apply_now.timestamp()),
                )
            )
            ack_late_fail = cb_svc2.process_raw_callback(
                _signed_callback_bytes(
                    delivery_id=dlv_tx_id,
                    status="failed",
                    secret=cb_secret,
                    timestamp=int(cb_apply_now.timestamp()) + 1,
                )
            )
        with rt_engine.connect() as conn:
            st_after_cb = conn.execute(
                text("SELECT status FROM app.notification_deliveries WHERE delivery_id = :did"),
                {"did": dlv_tx_id},
            ).scalar_one()
            rcpt_cnt = conn.execute(
                text("SELECT COUNT(*) FROM app.notification_callback_receipts WHERE delivery_id = :did"),
                {"did": dlv_tx_id},
            ).scalar_one()
        results["callback_authentication_and_replay_db"] = (
            "PASS"
            if (
                undispatched_rejected
                and bad_sig_rejected
                and ack1.status == "delivered"
                and ack_dup.status == "delivered"
                and ack_late_fail.status == "delivered"
                and st_after_cb == "DELIVERED"
                and rcpt_cnt == 2
            )
            else "FAIL"
        )

        # 5. ScheduledSlaMonitor atomic DB claim as NOBYPASSRLS runtime role
        sla_gid = uuid.uuid4()
        created_grievance_ids.append(sla_gid)
        sla_sub = cb_now - timedelta(days=2, hours=20)
        sla_due = sla_sub + timedelta(days=3)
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
                    ":gid, :trk, :cid, 'SLA monitor verify grievance', "
                    "'Synthetic active grievance near SLA deadline for verify.', 'en', "
                    "'C003', 'D002', 'Hadgaon', 'Main road', "
                    "'IN_PROGRESS', 'MEDIUM', 3, :due, false, false, true, 'WEB', :sub, :sub, :sub, 1)"
                ),
                {
                    "gid": sla_gid,
                    "trk": f"NYAY-2026-VN{uuid.uuid4().hex[:10].upper()}",
                    "cid": VERIFIER_CITIZEN_ID,
                    "due": sla_due,
                    "sub": sla_sub,
                },
            )

        mon = ScheduledSlaMonitor(
            SessionLocal,
            settings=rt_settings,
            clock=lambda: cb_now,
            enabled=True,
        )
        run1 = mon.run_once()
        run2 = mon.run_once()
        with isolated.engine.connect() as conn:
            sla_outbox_ids = list(
                conn.execute(
                    text("SELECT outbox_id FROM app.sla_alert_claims WHERE grievance_id = :gid"),
                    {"gid": sla_gid},
                ).scalars()
            )
            if pre_outbox_ids:
                new_outbox_ids = list(
                    conn.execute(
                        text(
                            "SELECT id FROM app.notification_outbox "
                            "WHERE NOT (id = ANY(:pre_oids))"
                        ),
                        {"pre_oids": pre_outbox_ids},
                    ).scalars()
                )
            else:
                new_outbox_ids = list(
                    conn.execute(text("SELECT id FROM app.notification_outbox")).scalars()
                )
        for oid in new_outbox_ids:
            if oid not in created_outbox_ids:
                created_outbox_ids.append(oid)
        results["sla_monitoring_atomic_claim_and_outbox"] = (
            "PASS"
            if (
                run1.claims_created >= 1
                and run1.outbox_enqueued >= 1
                and run2.claims_created == 0
                and run2.skipped_duplicates >= 1
                and len(sla_outbox_ids) == 1
            )
            else "FAIL"
        )

        # 6. Transaction rollback atomicity
        rb_ak = f"ak:rb:{uuid.uuid4().hex[:12]}"
        with SessionLocal() as s_rb:
            NotificationOutboxService(s_rb, enabled=True, settings=rt_settings).enqueue_intent(
                action_key=rb_ak,
                grievance_id=None,
                source_event_id=None,
                event_type="GRIEVANCE_REGISTERED",
                recipient_alias="citizen-demo",
                preferred_language="mr",
                template="grievance_registered",
                is_sensitive_masked=False,
            )
            s_rb.rollback()
        with rt_engine.connect() as conn:
            rb_cnt = conn.execute(
                text("SELECT COUNT(*) FROM app.notification_outbox WHERE action_key = :ak"),
                {"ak": rb_ak},
            ).scalar_one()
        results["transaction_safety_rollback_atomicity"] = "PASS" if rb_cnt == 0 else "FAIL"

        # 7. Schema & payload zero-PII/zero-secret verification
        with rt_engine.connect() as conn:
            cols = {
                str(c).casefold()
                for c in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'app' AND table_name IN :tbls"
                    ).bindparams(bindparam("tbls", expanding=True)),
                    {"tbls": list(_REQUIRED_TABLES)},
                ).scalars()
            }
            forbidden_cols = {"phone", "email", "mobile", "aadhaar", "pan", "description", "raw_text", "citizen_name", "secret", "token", "password", "authorization"}
            payload_texts = list(
                conn.execute(
                    text("SELECT canonical_payload FROM app.notification_deliveries WHERE outbox_id = ANY(:oids)"),
                    {"oids": created_outbox_ids or [uuid.uuid4()]},
                ).scalars()
            )
        payloads_clean = all(
            evt_secret not in txt and cb_secret not in txt and "@" not in txt
            for txt in payload_texts
        )
        results["privacy_no_pii_columns_or_secrets"] = (
            "PASS" if (not (cols & forbidden_cols) and payloads_clean) else "FAIL"
        )
    except BaseException as exc:
        primary_exc = exc
        raise
    finally:
        try:
            try:
                if rt_engine is not None:
                    rt_engine.dispose()
            finally:
                if isolated is not None:
                    try:
                        # Clean temporary verification records inside isolated DB & verify preservation
                        with isolated.engine.begin() as conn:
                            if created_outbox_ids:
                                conn.execute(
                                    text("DELETE FROM app.sla_alert_claims WHERE outbox_id = ANY(:oids)"),
                                    {"oids": created_outbox_ids},
                                )
                                dlv_ids = list(
                                    conn.execute(
                                        text("SELECT delivery_id FROM app.notification_deliveries WHERE outbox_id = ANY(:oids)"),
                                        {"oids": created_outbox_ids},
                                    ).scalars()
                                )
                                if dlv_ids:
                                    conn.execute(
                                        text("DELETE FROM app.notification_callback_receipts WHERE delivery_id = ANY(:dids)"),
                                        {"dids": dlv_ids},
                                    )
                                    conn.execute(
                                        text("DELETE FROM app.notification_delivery_attempts WHERE delivery_id = ANY(:dids)"),
                                        {"dids": dlv_ids},
                                    )
                                    conn.execute(
                                        text("DELETE FROM app.notification_deliveries WHERE delivery_id = ANY(:dids)"),
                                        {"dids": dlv_ids},
                                    )
                                conn.execute(
                                    text("DELETE FROM app.notification_outbox WHERE id = ANY(:oids)"),
                                    {"oids": created_outbox_ids},
                                )
                            if created_grievance_ids:
                                conn.execute(
                                    text("DELETE FROM app.sla_alert_claims WHERE grievance_id = ANY(:gids)"),
                                    {"gids": created_grievance_ids},
                                )
                                conn.execute(
                                    text("DELETE FROM app.grievances WHERE id = ANY(:gids)"),
                                    {"gids": created_grievance_ids},
                                )

                        with isolated.engine.connect() as conn:
                            conn.execute(text("SET TRANSACTION READ ONLY"))
                            after_c, after_d = collect_phase6_2_table_fingerprints(conn)
                            conn.rollback()
                        results["database_preservation"] = (
                            "PASS" if (before_c == after_c and before_d == after_d) else "FAIL"
                        )
                    except BaseException:
                        if primary_exc is None:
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
    return results


def _run_hosted_read_only_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    if os.getenv("HOSTED_VERIFY_OPT_IN", "").lower() != "true":
        for k in HOSTED_MANDATORY_CHECKS:
            results[k] = "FAIL" if k == "hosted_opt_in_verified" else "SKIPPED"
        return results
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        results["hosted_opt_in_verified"] = "PASS"
        results["hosted_db_connection"] = "FAIL"
        return results
    results["hosted_opt_in_verified"] = "PASS"
    parsed = make_url(raw_url).set(drivername="postgresql+psycopg")
    engine = create_engine(parsed.render_as_string(hide_password=False))
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            ro_val = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            results["hosted_db_connection"] = "PASS"
            results["hosted_read_only_transaction"] = "PASS" if str(ro_val).lower() == "on" else "FAIL"
            conn.rollback()
        c = verify_notification_db_contract(engine, prefix="hosted_")
        results["hosted_notification_schema_present"] = c["hosted_notification_schema_in_app_only"]
        results["hosted_security_rls_and_revoked_privileges"] = c["hosted_security_rls_and_revoked_client_privileges"]
    except Exception as exc:
        results["hosted_db_connection"] = f"FAIL ({_sanitized_error(exc)})"
    finally:
        engine.dispose()
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Phase 6.2 notification outbox.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--docker", action="store_true")
    group.add_argument("--hosted-read-only", action="store_true")
    args = parser.parse_args(argv)

    if args.docker:
        mode = "DOCKER"
        mandatory = DOCKER_MANDATORY_CHECKS
        results = _run_docker_checks()
    elif args.hosted_read_only:
        mode = "HOSTED READ-ONLY"
        mandatory = HOSTED_MANDATORY_CHECKS
        results = _run_hosted_read_only_checks()
    else:
        mode = "OFFLINE"
        mandatory = OFFLINE_MANDATORY_CHECKS
        results = _run_offline_checks()

    print(f"PHASE 6.2 NOTIFICATION VERIFICATION ({mode})")
    passed = 0
    for key in sorted(mandatory):
        status = results.get(key, "MISSING")
        print(f"{key:<52} {status}")
        if status == "PASS":
            passed += 1
    print(f"Mandatory checks passed: {passed}/{len(mandatory)}")
    ok = passed == len(mandatory)
    print(f"FINAL RESULT: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
