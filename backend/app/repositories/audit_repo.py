from typing import Any

from pymongo.errors import PyMongoError

from app.core.db import get_mongo_db, get_pg_conn


def list_audit_log(trip_id: int, limit: int = 40) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT audit_id, table_name, operation, row_pk, before_img, after_img, changed_at, "
                "tableoid::regclass::text AS partition_name "
                "FROM audit_log WHERE trip_id = %s ORDER BY changed_at DESC, audit_id DESC LIMIT %s",
                (trip_id, limit),
            )
            return cur.fetchall()


def list_nosql_documents(trip_id: int, limit: int = 20) -> dict[str, Any]:
    collections = {
        "llm_conversations": "created_at", "supplier_snapshots": "captured_at", "itinerary_drafts": "created_at",
    }
    try:
        mongo = get_mongo_db()
        docs = {
            name: [
                {**d, "_id": str(d["_id"])}
                for d in mongo[name].find({"trip_id": trip_id}).sort(order, -1).limit(limit)
            ]
            for name, order in collections.items()
        }
    except (RuntimeError, PyMongoError):
        return {"available": False, **{name: [] for name in collections}}
    return {"available": True, **docs}


def get_system_status() -> dict[str, Any]:
    pg_ok = False
    mongo_ok = False
    counts: dict[str, Any] = {}
    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT "
                    "(SELECT COUNT(*) FROM trip) AS trips, "
                    "(SELECT COUNT(*) FROM capacity_slot) AS capacity_slots, "
                    "(SELECT COUNT(*) FROM booking_saga) AS sagas, "
                    "(SELECT COUNT(*) FROM audit_log) AS audit_rows"
                )
                counts = cur.fetchone()
        pg_ok = True
    except Exception:
        pg_ok = False

    try:
        mongo = get_mongo_db()
        mongo.command("ping")
        counts["mongo_snapshots"] = mongo["supplier_snapshots"].count_documents({})
        counts["mongo_llm_logs"] = mongo["llm_conversations"].count_documents({})
        mongo_ok = True
    except Exception:
        mongo_ok = False

    return {"postgresql": pg_ok, "mongodb": mongo_ok, "metrics": counts}
