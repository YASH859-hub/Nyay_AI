"""PostgreSQL-backed LangGraph checkpointer scoped strictly to schema `app`."""

from __future__ import annotations

import threading
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ...core.config import Settings, get_settings
from ...core.exceptions import DatabaseNotConfiguredError
from ...database.connection import normalize_database_url
from ...services.exceptions import ServiceUnavailableError

_POOL_LOCK = threading.Lock()
_CHECKPOINT_POOL: ConnectionPool[Any] | None = None
_CHECKPOINT_POOL_CONNINFO: str | None = None
_SCHEMA_VERIFIED = False


def _configure_app_connection(conn: Any) -> None:
    """Scope every pooled checkpoint connection cleanly to the protected `app` schema."""
    conn.execute("SET search_path TO app, pg_catalog")


def _build_libpq_conninfo(settings: Settings) -> str:
    if settings.database_url is None:
        raise DatabaseNotConfiguredError(
            "DATABASE_URL must be configured for persistent AI workflow checkpoints."
        )
    normalized = normalize_database_url(settings.database_url)
    libpq_url = normalized.set(drivername="postgresql")
    return libpq_url.render_as_string(hide_password=False)


def verify_checkpoint_schema(saver: PostgresSaver) -> None:
    """Verify migration 009 tables, columns, indexes, and version metadata in `app` without DDL."""
    expected_max_ver = len(PostgresSaver.MIGRATIONS) - 1
    audit_sql = """
    WITH app_ns AS (
        SELECT oid
        FROM pg_catalog.pg_namespace
        WHERE nspname = 'app'
    ),
    req_tables AS (
        SELECT c.oid, c.relname
        FROM pg_catalog.pg_class AS c
        JOIN app_ns AS n ON n.oid = c.relnamespace
        WHERE c.relname IN (
            'checkpoint_migrations',
            'checkpoints',
            'checkpoint_blobs',
            'checkpoint_writes'
        )
          AND c.relkind IN ('r', 'p')
    ),
    pk_ok AS (
        SELECT COUNT(DISTINCT con.conrelid) AS pk_cnt
        FROM pg_catalog.pg_constraint AS con
        JOIN req_tables AS rt ON rt.oid = con.conrelid
        WHERE con.contype = 'p' AND con.convalidated
    ),
    idx_ok AS (
        SELECT COUNT(DISTINCT idx.relname) AS idx_cnt
        FROM pg_catalog.pg_index AS i
        JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
        JOIN app_ns AS n ON n.oid = idx.relnamespace
        WHERE idx.relname IN (
            'checkpoints_thread_id_idx',
            'checkpoint_blobs_thread_id_idx',
            'checkpoint_writes_thread_id_idx'
        )
          AND i.indisvalid
          AND i.indisready
    ),
    col_contracts AS (
        SELECT
            rt.relname AS tbl,
            a.attname AS col,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS typ,
            a.attnotnull AS is_not_null
        FROM pg_catalog.pg_attribute AS a
        JOIN req_tables AS rt ON rt.oid = a.attrelid
        WHERE a.attnum > 0 AND NOT a.attisdropped
    ),
    col_checks AS (
        SELECT
            EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_migrations' AND col='v' AND typ='integer' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint_ns' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint' AND typ='jsonb' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='metadata' AND typ='jsonb' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='checkpoint_ns' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='channel' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='version' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='type' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='blob' AND typ='bytea' AND NOT is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='checkpoint_ns' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='checkpoint_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='task_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='idx' AND typ='integer' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='channel' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='blob' AND typ='bytea' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='task_path' AND typ='text' AND is_not_null)
            AS cols_valid
    ),
    mig_stats AS (
        SELECT
            COUNT(DISTINCT v) AS mig_cnt,
            COALESCE(MIN(v), -1) AS mig_min,
            COALESCE(MAX(v), -1) AS mig_max
        FROM app.checkpoint_migrations
    )
    SELECT
        (pg_catalog.current_schemas(false))[1] = 'app' AS search_path_ok,
        (SELECT COUNT(*) FROM req_tables) AS tbl_cnt,
        (SELECT pk_cnt FROM pk_ok) AS pk_cnt,
        (SELECT idx_cnt FROM idx_ok) AS idx_cnt,
        (SELECT cols_valid FROM col_checks) AS cols_valid,
        (SELECT mig_cnt FROM mig_stats) AS mig_cnt,
        (SELECT mig_min FROM mig_stats) AS mig_min,
        (SELECT mig_max FROM mig_stats) AS mig_max
    """
    try:
        with saver._cursor() as cur:
            cur.execute(audit_sql)
            row = cur.fetchone()
    except ServiceUnavailableError:
        raise
    except Exception as exc:
        raise ServiceUnavailableError(
            "AI checkpoint storage is not initialized (migration 009 required)."
        ) from exc

    if not row:
        raise ServiceUnavailableError(
            "AI checkpoint storage is not initialized (migration 009 required)."
        )
    # Reject lightweight unmigrated test stubs or invalid live catalog state strictly.
    if not (
        row.get("search_path_ok") is True
        and int(row.get("tbl_cnt") or 0) == 4
        and int(row.get("pk_cnt") or 0) == 4
        and int(row.get("idx_cnt") or 0) == 3
        and row.get("cols_valid") is True
        and int(row.get("mig_cnt") or 0) == expected_max_ver + 1
        and int(row.get("mig_min") if row.get("mig_min") is not None else -1) == 0
        and int(row.get("mig_max") if row.get("mig_max") is not None else -1) == expected_max_ver
    ):
        raise ServiceUnavailableError(
            "AI checkpoint storage schema or migration metadata is invalid (migration 009 required)."
        )


def get_postgres_checkpointer(settings: Settings | None = None) -> PostgresSaver:
    """Return a PostgresSaver backed by a pooled connection targeting schema `app`."""
    global _CHECKPOINT_POOL, _CHECKPOINT_POOL_CONNINFO, _SCHEMA_VERIFIED
    active_settings = settings or get_settings()
    conninfo = _build_libpq_conninfo(active_settings)

    with _POOL_LOCK:
        if _CHECKPOINT_POOL is None or _CHECKPOINT_POOL_CONNINFO != conninfo:
            if _CHECKPOINT_POOL is not None:
                try:
                    _CHECKPOINT_POOL.close()
                except Exception:
                    pass
            _CHECKPOINT_POOL = ConnectionPool(
                conninfo=conninfo,
                min_size=0,
                max_size=active_settings.ai_checkpoint_pool_max_size,
                timeout=active_settings.ai_checkpoint_pool_timeout_seconds,
                open=True,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                    "connect_timeout": active_settings.database_connect_timeout,
                },
                configure=_configure_app_connection,
            )
            _CHECKPOINT_POOL_CONNINFO = conninfo
            _SCHEMA_VERIFIED = False

        saver = PostgresSaver(_CHECKPOINT_POOL)
        if not _SCHEMA_VERIFIED:
            try:
                verify_checkpoint_schema(saver)
            except ServiceUnavailableError:
                raise
            except Exception as exc:
                raise ServiceUnavailableError(
                    "AI checkpoint database is currently unavailable."
                ) from exc
            _SCHEMA_VERIFIED = True
        return saver


def close_postgres_checkpointer() -> None:
    """Dispose the process-wide checkpoint pool on shutdown or test reset."""
    global _CHECKPOINT_POOL, _CHECKPOINT_POOL_CONNINFO, _SCHEMA_VERIFIED
    with _POOL_LOCK:
        pool = _CHECKPOINT_POOL
        _CHECKPOINT_POOL = None
        _CHECKPOINT_POOL_CONNINFO = None
        _SCHEMA_VERIFIED = False
    if pool is not None:
        pool.close()
