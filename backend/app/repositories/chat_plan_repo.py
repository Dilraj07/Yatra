import json
from datetime import datetime, timezone
from typing import Any, Optional

from app.core.db import get_pg_conn


def _json_dumps(value: Any) -> str:
    return json.dumps(value, default=str)


def create_plan_action(
    *,
    conversation_id: int,
    trip_id: int,
    action_type: str,
    title: str,
    summary: str = "",
    payload: dict[str, Any] | None = None,
    source_message_id: Optional[int] = None,
    itinerary_id: Optional[int] = None,
    target_leg_id: Optional[int] = None,
    poi_id: Optional[int] = None,
    slot_id: Optional[int] = None,
    hold_id: Optional[int] = None,
    proposal_id: Optional[int] = None,
    requested_by_user_id: Optional[int] = None,
    status: str = "PENDING_CONFIRMATION",
    decided_by_user_id: Optional[int] = None,
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_plan_action (
                    conversation_id, source_message_id, trip_id, itinerary_id, target_leg_id,
                    poi_id, slot_id, hold_id, proposal_id, action_type, title, summary,
                    payload_json, status, requested_by_user_id, decided_by_user_id, decided_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s, %s, %s, %s
                )
                RETURNING action_id
                """,
                (
                    conversation_id,
                    source_message_id,
                    trip_id,
                    itinerary_id,
                    target_leg_id,
                    poi_id,
                    slot_id,
                    hold_id,
                    proposal_id,
                    action_type,
                    title.strip()[:200],
                    summary.strip(),
                    _json_dumps(payload or {}),
                    status,
                    requested_by_user_id,
                    decided_by_user_id,
                    datetime.now(timezone.utc) if decided_by_user_id is not None else None,
                ),
            )
            aid = cur.fetchone()["action_id"]
            conn.commit()
            return get_plan_action(aid) or {}


def get_plan_action(action_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.*,
                       ru.full_name AS requested_by_name,
                       du.full_name AS decided_by_name,
                       p.name AS poi_name,
                       cs.circuit AS slot_circuit,
                       cs.price_inr AS slot_price_inr
                FROM chat_plan_action a
                LEFT JOIN app_user ru ON ru.user_id = a.requested_by_user_id
                LEFT JOIN app_user du ON du.user_id = a.decided_by_user_id
                LEFT JOIN poi p ON p.poi_id = a.poi_id
                LEFT JOIN capacity_slot cs ON cs.slot_id = a.slot_id
                WHERE a.action_id = %s
                """,
                (action_id,),
            )
            return cur.fetchone()


def list_plan_actions(conversation_id: int, status: Optional[str] = None) -> list[dict[str, Any]]:
    conds = ["a.conversation_id = %s"]
    params: list[Any] = [conversation_id]
    if status:
        conds.append("a.status = %s")
        params.append(status)

    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT a.*,
                       ru.full_name AS requested_by_name,
                       du.full_name AS decided_by_name,
                       p.name AS poi_name,
                       cs.circuit AS slot_circuit,
                       cs.price_inr AS slot_price_inr
                FROM chat_plan_action a
                LEFT JOIN app_user ru ON ru.user_id = a.requested_by_user_id
                LEFT JOIN app_user du ON du.user_id = a.decided_by_user_id
                LEFT JOIN poi p ON p.poi_id = a.poi_id
                LEFT JOIN capacity_slot cs ON cs.slot_id = a.slot_id
                WHERE {' AND '.join(conds)}
                ORDER BY CASE a.status WHEN 'PENDING_CONFIRMATION' THEN 1 ELSE 2 END, a.created_at DESC
                LIMIT 50
                """,
                tuple(params),
            )
            return cur.fetchall()


def claim_plan_action_decision(action_id: int, actor_user_id: int, target_status: str) -> dict[str, Any] | None:
    """Atomically claim a PENDING_CONFIRMATION plan action so concurrent clicks cannot double-apply."""
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE chat_plan_action
                   SET status = %s,
                       decided_by_user_id = %s,
                       decided_at = NOW(),
                       updated_at = NOW()
                 WHERE action_id = %s AND status = 'PENDING_CONFIRMATION'
                RETURNING action_id
                """,
                (target_status, actor_user_id, action_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return None
    return get_plan_action(action_id)


def update_plan_action(action_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {
        "source_message_id",
        "itinerary_id",
        "target_leg_id",
        "poi_id",
        "slot_id",
        "hold_id",
        "proposal_id",
        "status",
        "summary",
        "error_message",
        "decided_by_user_id",
        "decided_at",
    }
    sets: list[str] = []
    params: list[Any] = []
    for k, v in fields.items():
        if k == "payload":
            sets.append("payload_json = %s::jsonb")
            params.append(_json_dumps(v))
        elif k in allowed:
            sets.append(f"{k} = %s")
            params.append(v)
    if not sets:
        return get_plan_action(action_id)
    sets.append("updated_at = NOW()")
    params.append(action_id)
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE chat_plan_action SET {', '.join(sets)} WHERE action_id = %s", tuple(params))
            conn.commit()
    return get_plan_action(action_id)
