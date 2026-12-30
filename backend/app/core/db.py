from contextlib import contextmanager
import logging
from pathlib import Path
from typing import Any, Generator
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pymongo import MongoClient

from app.core.config import settings
from app.core.exceptions import DomainError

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
        "006_booking_saga_history.sql",
        "007_demo_integrity.sql",
        "008_unify_trip_chat.sql",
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


def publish_demo_slots() -> int:
    """Keep the demo monuments bookable for the coming weeks."""
    if pg_pool is None or not settings.demo_slot_days:
        return 0
    try:
        with pg_pool.connection(timeout=settings.pg_pool_timeout_secs) as conn:
            added = conn.execute("SELECT fn_publish_demo_slots(%s) AS n", (settings.demo_slot_days,)).fetchone()["n"]
            conn.commit()
        return added
    except psycopg.Error as exc:
        logger.warning("Demo ticket slots were not refreshed: %s", exc)
        return 0


def _normalized_database_url() -> str:
    url = (settings.database_url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def _safe_db_target(url: str) -> str:
    try:
        parsed = urlparse(url)
        host = parsed.hostname or "unknown-host"
        port = f":{parsed.port}" if parsed.port else ""
        db = parsed.path or "/postgres"
        return f"{host}{port}{db}"
    except Exception:
        return "invalid-url"


def diagnose_pg_connection() -> str:
    """Probe PostgreSQL directly to expose sanitized host + root error when pool checkout times out."""
    url = _normalized_database_url()
    target = _safe_db_target(url)
    try:
        with psycopg.connect(url, connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return f"target={target} | direct connect succeeded (pool saturated)"
    except Exception as exc:
        msg = str(exc).strip().replace("\n", " ")
        return f"target={target} | {type(exc).__name__}: {msg}"


def init_db() -> None:
    global pg_pool, mongo_client
    db_url = _normalized_database_url()
    logger.info("Initializing PostgreSQL pool for %s", _safe_db_target(db_url))
    pg_pool = ConnectionPool(
        conninfo=db_url,
        min_size=1,
        max_size=10,
        timeout=settings.pg_pool_timeout_secs,
        max_idle=240.0,
        check=getattr(ConnectionPool, "check_connection", None),
        kwargs={"row_factory": dict_row},
        open=True,
    )
    ensure_chat_schema()
    publish_demo_slots()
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
    try:
        with pg_pool.connection(timeout=settings.pg_pool_timeout_secs) as conn:
            yield conn
    except PoolTimeout as exc:
        raise DomainError(
            f"Database connection failed ({diagnose_pg_connection()})",
            status_code=503,
            error_code="DATABASE_UNAVAILABLE",
        ) from exc


def get_mongo_db():
    if mongo_client is None:
        raise RuntimeError("MongoDB client is not initialized")
    return mongo_client[settings.mongo_db]
