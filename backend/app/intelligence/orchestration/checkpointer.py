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
    if normalized.port == 6543:
        raise DatabaseNotConfiguredError(
            "Transaction pooler connections (port 6543) are incompatible with PostgresSaver; "
            "use the PostgreSQL session pooler (port 5432) or a direct PostgreSQL connection."
        )
    libpq_url = normalized.set(drivername="postgresql")
    return libpq_url.render_as_string(hide_password=False)


def verify_checkpoint_schema(saver: PostgresSaver) -> None:
    """Verify migration 009 schema, PK order, index targets, defaults, RLS & runtime visibility without DDL."""
    expected_max_ver = len(PostgresSaver.MIGRATIONS) - 1
    audit_sql = """
    WITH app_ns AS (
        SELECT oid
        FROM pg_catalog.pg_namespace
        WHERE nspname = 'app'
    ),
    pub_ns AS (
        SELECT oid
        FROM pg_catalog.pg_namespace
        WHERE nspname = 'public'
    ),
    req_tables AS (
        SELECT c.oid, c.relname, c.relowner, c.relrowsecurity, c.relforcerowsecurity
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
    pub_shadow AS (
        SELECT COUNT(*) AS pub_cnt
        FROM pg_catalog.pg_class AS c
        JOIN pub_ns AS n ON n.oid = c.relnamespace
        WHERE c.relname IN (
            'checkpoint_migrations',
            'checkpoints',
            'checkpoint_blobs',
            'checkpoint_writes'
        )
    ),
    pk_cols AS (
        SELECT
            rt.relname AS tbl,
            ARRAY_AGG(a.attname ORDER BY ord.n)::text[] AS cols
        FROM pg_catalog.pg_constraint AS con
        JOIN req_tables AS rt ON rt.oid = con.conrelid
        JOIN LATERAL pg_catalog.unnest(con.conkey) WITH ORDINALITY AS ord(attnum, n) ON TRUE
        JOIN pg_catalog.pg_attribute AS a
          ON a.attrelid = con.conrelid AND a.attnum = ord.attnum
        WHERE con.contype = 'p' AND con.convalidated
        GROUP BY rt.relname
    ),
    pk_ok AS (
        SELECT (
            EXISTS(SELECT 1 FROM pk_cols WHERE tbl='checkpoint_migrations' AND cols = ARRAY['v']::text[])
            AND EXISTS(SELECT 1 FROM pk_cols WHERE tbl='checkpoints' AND cols = ARRAY['thread_id','checkpoint_ns','checkpoint_id']::text[])
            AND EXISTS(SELECT 1 FROM pk_cols WHERE tbl='checkpoint_blobs' AND cols = ARRAY['thread_id','checkpoint_ns','channel','version']::text[])
            AND EXISTS(SELECT 1 FROM pk_cols WHERE tbl='checkpoint_writes' AND cols = ARRAY['thread_id','checkpoint_ns','checkpoint_id','task_id','idx']::text[])
        ) AS pk_valid
    ),
    idx_defs AS (
        SELECT
            idx.relname AS idx_name,
            rt.relname AS parent_tbl,
            ARRAY_AGG(a.attname ORDER BY ord.n)::text[] AS cols
        FROM pg_catalog.pg_index AS i
        JOIN pg_catalog.pg_class AS idx ON idx.oid = i.indexrelid
        JOIN app_ns AS n ON n.oid = idx.relnamespace
        JOIN req_tables AS rt ON rt.oid = i.indrelid
        JOIN LATERAL pg_catalog.unnest(i.indkey) WITH ORDINALITY AS ord(attnum, n) ON TRUE
        JOIN pg_catalog.pg_attribute AS a
          ON a.attrelid = i.indrelid AND a.attnum = ord.attnum
        WHERE i.indisvalid AND i.indisready
          AND idx.relname IN (
              'checkpoints_thread_id_idx',
              'checkpoint_blobs_thread_id_idx',
              'checkpoint_writes_thread_id_idx'
          )
        GROUP BY idx.relname, rt.relname
    ),
    idx_ok AS (
        SELECT (
            EXISTS(SELECT 1 FROM idx_defs WHERE idx_name='checkpoints_thread_id_idx' AND parent_tbl='checkpoints' AND cols = ARRAY['thread_id']::text[])
            AND EXISTS(SELECT 1 FROM idx_defs WHERE idx_name='checkpoint_blobs_thread_id_idx' AND parent_tbl='checkpoint_blobs' AND cols = ARRAY['thread_id']::text[])
            AND EXISTS(SELECT 1 FROM idx_defs WHERE idx_name='checkpoint_writes_thread_id_idx' AND parent_tbl='checkpoint_writes' AND cols = ARRAY['thread_id']::text[])
        ) AS idx_valid
    ),
    col_contracts AS (
        SELECT
            rt.relname AS tbl,
            a.attname AS col,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS typ,
            a.attnotnull AS is_not_null,
            pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS def_expr
        FROM pg_catalog.pg_attribute AS a
        JOIN req_tables AS rt ON rt.oid = a.attrelid
        LEFT JOIN pg_catalog.pg_attrdef AS ad
          ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        WHERE a.attnum > 0 AND NOT a.attisdropped
    ),
    col_checks AS (
        SELECT
            EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_migrations' AND col='v' AND typ='integer' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint_ns' AND typ='text' AND is_not_null AND def_expr = $q$''::text$q$)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='parent_checkpoint_id' AND typ='text' AND NOT is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='type' AND typ='text' AND NOT is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='checkpoint' AND typ='jsonb' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoints' AND col='metadata' AND typ='jsonb' AND is_not_null AND def_expr = $q$'{}'::jsonb$q$)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='checkpoint_ns' AND typ='text' AND is_not_null AND def_expr = $q$''::text$q$)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='channel' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='version' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='type' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_blobs' AND col='blob' AND typ='bytea' AND NOT is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='thread_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='checkpoint_ns' AND typ='text' AND is_not_null AND def_expr = $q$''::text$q$)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='checkpoint_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='task_id' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='idx' AND typ='integer' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='channel' AND typ='text' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='type' AND typ='text' AND NOT is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='blob' AND typ='bytea' AND is_not_null)
            AND EXISTS(SELECT 1 FROM col_contracts WHERE tbl='checkpoint_writes' AND col='task_path' AND typ='text' AND is_not_null AND def_expr = $q$''::text$q$)
            AS cols_valid
    ),
    rls_sec AS (
        SELECT
            (SELECT COUNT(*) FROM req_tables WHERE relrowsecurity) = 4 AS rls_ok,
            (
                NOT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_policy AS pol
                    JOIN req_tables AS rt ON rt.oid = pol.polrelid
                    WHERE 0 = ANY(pol.polroles)
                       OR EXISTS (
                           SELECT 1 FROM pg_catalog.pg_roles AS r
                           WHERE r.oid = ANY(pol.polroles)
                             AND r.rolname IN ('anon', 'authenticated')
                       )
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM req_tables AS rt
                    CROSS JOIN pg_catalog.pg_roles AS r
                    WHERE r.rolname IN ('anon', 'authenticated')
                      AND (
                          pg_catalog.has_table_privilege(r.rolname, rt.oid, 'SELECT')
                          OR pg_catalog.has_table_privilege(r.rolname, rt.oid, 'INSERT')
                          OR pg_catalog.has_table_privilege(r.rolname, rt.oid, 'UPDATE')
                          OR pg_catalog.has_table_privilege(r.rolname, rt.oid, 'DELETE')
                          OR pg_catalog.has_any_column_privilege(r.rolname, rt.oid, 'SELECT')
                          OR pg_catalog.has_any_column_privilege(r.rolname, rt.oid, 'INSERT')
                          OR pg_catalog.has_any_column_privilege(r.rolname, rt.oid, 'UPDATE')
                      )
                )
            ) AS client_priv_ok,
            (
                SELECT COUNT(*) = 4
                FROM req_tables AS rt
                CROSS JOIN (
                    SELECT oid, rolsuper, rolbypassrls
                    FROM pg_catalog.pg_roles
                    WHERE rolname = current_user
                ) AS me
                WHERE NOT rt.relrowsecurity
                   OR me.rolsuper
                   OR me.rolbypassrls
                   OR (NOT rt.relforcerowsecurity AND rt.relowner = me.oid)
                   OR EXISTS (
                       SELECT 1
                       FROM pg_catalog.pg_policy AS pol
                       WHERE pol.polrelid = rt.oid
                         AND pol.polpermissive
                         AND (
                             0 = ANY(pol.polroles)
                             OR EXISTS (
                                 SELECT 1 FROM pg_catalog.pg_roles AS pr
                                 WHERE pr.oid = ANY(pol.polroles)
                                   AND pg_catalog.pg_has_role(current_user, pr.rolname, 'MEMBER')
                             )
                         )
                   )
            ) AS runtime_rls_ok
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
        (SELECT pub_cnt FROM pub_shadow) AS pub_cnt,
        (SELECT pk_valid FROM pk_ok) AS pk_valid,
        (SELECT idx_valid FROM idx_ok) AS idx_valid,
        (SELECT cols_valid FROM col_checks) AS cols_valid,
        (SELECT rls_ok FROM rls_sec) AS rls_ok,
        (SELECT client_priv_ok FROM rls_sec) AS client_priv_ok,
        (SELECT runtime_rls_ok FROM rls_sec) AS runtime_rls_ok,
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
        and int(row.get("pub_cnt") if row.get("pub_cnt") is not None else -1) == 0
        and row.get("pk_valid") is True
        and row.get("idx_valid") is True
        and row.get("cols_valid") is True
        and row.get("rls_ok") is True
        and row.get("client_priv_ok") is True
        and row.get("runtime_rls_ok") is True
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
            except BaseException as exc:
                failed_pool = _CHECKPOINT_POOL
                _CHECKPOINT_POOL = None
                _CHECKPOINT_POOL_CONNINFO = None
                _SCHEMA_VERIFIED = False
                if failed_pool is not None:
                    try:
                        failed_pool.close()
                    except Exception:
                        pass
                if isinstance(exc, ServiceUnavailableError):
                    raise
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
