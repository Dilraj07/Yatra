from contextlib import contextmanager
import logging
from pathlib import Path
from typing import Any, Generator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pymongo import MongoClient

from app.core.config import settings

logger = logging.getLogger("yatra.db")

pg_pool: ConnectionPool | None = None
mongo_client: MongoClient | None = None

_DB_DIR = Path(__file__).resolve().parents[3] / "database"
_MIGRATIONS_DIR = _DB_DIR / "migrations"


def _bootstrap_base_schema() -> None:
    """Apply schema.sql and seed.sql when connecting to an empty PostgreSQL database."""
    schema_path = _DB_DIR / "schema.sql"
    if pg_pool is None or not schema_path.exists():
        return
    try:
        with pg_pool.connection(timeout=5.0) as conn:
            row = conn.execute("SELECT to_regclass('public.app_user') AS tbl").fetchone()
            if row and row.get("tbl"):
                return
            conn.execute(schema_path.read_text(encoding="utf-8"))
            seed_path = _DB_DIR / "seed.sql"
            if seed_path.exists():
                conn.execute(seed_path.read_text(encoding="utf-8"))
            conn.commit()
        logger.info("Bootstrapped base schema and seed data into PostgreSQL.")
    except Exception as exc:
        if not settings.allow_sandbox_fallback:
            raise RuntimeError(f"Base schema bootstrap failed in strict mode: {exc}") from exc
        logger.warning("Base schema bootstrap skipped/deferred: %s", exc)


def ensure_chat_schema() -> None:
    """Bootstrap base schema on empty DB, then apply idempotent migrations."""
    if pg_pool is None:
        return
    _bootstrap_base_schema()
    for filename in (
        "002_group_chat_system.sql",
        "003_agent_plan_orchestration.sql",
        "004_payment_system.sql",
        "005_chat_email_invitations.sql",
    ):
        sql_path = _MIGRATIONS_DIR / filename
        if not sql_path.exists():
            continue
        try:
            sql = sql_path.read_text(encoding="utf-8")
            with pg_pool.connection(timeout=settings.pg_pool_timeout_secs) as conn:
                conn.execute(sql)
                conn.commit()
            logger.info("Verified %s in PostgreSQL.", filename)
        except Exception as exc:
            if not settings.allow_sandbox_fallback:
                raise RuntimeError(f"Migration {filename} failed in strict mode: {exc}") from exc
            logger.warning("Migration %s skipped/deferred: %s", filename, exc)


def init_db() -> None:
    global pg_pool, mongo_client
    pg_pool = ConnectionPool(
        conninfo=settings.database_url,
        min_size=1,
        max_size=10,
        timeout=settings.pg_pool_timeout_secs,
        max_idle=240.0,
        check=getattr(ConnectionPool, "check_connection", None),
        kwargs={"row_factory": dict_row},
        open=True,
    )
    ensure_chat_schema()
    mongo_client = (
        MongoClient(settings.mongo_url, serverSelectionTimeoutMS=1500)
        if settings.mongo_url.strip()
        else None
    )


def close_db() -> None:
    global pg_pool, mongo_client
    if pg_pool is not None:
        pg_pool.close()
        pg_pool = None
    if mongo_client is not None:
        mongo_client.close()
        mongo_client = None


@contextmanager
def get_pg_conn() -> Generator[psycopg.Connection[Any], None, None]:
    if pg_pool is None:
        raise RuntimeError("PostgreSQL connection pool is not initialized")
    with pg_pool.connection(timeout=settings.pg_pool_timeout_secs) as conn:
        yield conn


def get_mongo_db():
    if mongo_client is None:
        raise RuntimeError("MongoDB client is not initialized")
    return mongo_client[settings.mongo_db]
