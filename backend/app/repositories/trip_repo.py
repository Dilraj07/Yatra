import json
from datetime import date, timedelta
from typing import Any

from app.core.db import get_pg_conn

_FALLBACK_TRIP = {
    "trip_id": 1,
    "organizer_id": 1,
    "organizer_name": "Dilraj Singh",
    "title": "Goa & Hampi Winter Heritage 2026",
    "start_date": "2026-12-18",
    "end_date": "2026-12-22",
    "quorum_pct": 60,
    "status": "PROPOSED",
    "created_at": "2026-11-20T10:00:00Z",
}

_LIVE_MEMBERS_STORE: list[dict[str, Any]] = [
    {"trip_id": 1, "user_id": 1, "full_name": "Dilraj Singh", "email": "dilraj@yatra.local", "role": "ORGANIZER", "budget_ceiling": 25000.0, "joining_city": "Bengaluru", "joined_at": "2026-11-20T10:00:00Z"},
    {"trip_id": 1, "user_id": 2, "full_name": "Arya Wadhwa", "email": "arya@yatra.local", "role": "MEMBER", "budget_ceiling": 25000.0, "joining_city": "Delhi", "joined_at": "2026-11-20T10:05:00Z"},
    {"trip_id": 1, "user_id": 3, "full_name": "Aarush Luthra", "email": "aarush@yatra.local", "role": "MEMBER", "budget_ceiling": 25000.0, "joining_city": "Mumbai", "joined_at": "2026-11-20T10:10:00Z"},
]


def list_trips(user_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        return conn.execute(
                    "SELECT t.trip_id, t.organizer_id, u.full_name AS organizer_name, t.title, "
                    "lower(t.travel_window) AS start_date, upper(t.travel_window) - 1 AS end_date, "
                    "t.quorum_pct, t.status, t.created_at, "
                    "(SELECT COUNT(*) FROM trip_member tm WHERE tm.trip_id = t.trip_id) AS member_count "
                    "FROM trip t JOIN app_user u ON u.user_id = t.organizer_id "
                    "JOIN trip_member mine ON mine.trip_id = t.trip_id AND mine.user_id = %s "
                    "ORDER BY t.trip_id DESC",
                    (user_id,),
        ).fetchall()


def is_trip_member(trip_id: int, user_id: int) -> bool:
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM trip_member WHERE trip_id = %s AND user_id = %s", (trip_id, user_id)
        ).fetchone() is not None


def create_trip_with_organizer(
    organizer_id: int,
    title: str,
    start_date: date,
    end_date: date,
    quorum_pct: int,
    budget_ceiling: float,
    joining_city: str,
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO trip (organizer_id, title, travel_window, quorum_pct, status) "
                "VALUES (%s, %s, daterange(%s, %s, '[]'), %s, 'PROPOSED') "
                "RETURNING trip_id, organizer_id, title, lower(travel_window) AS start_date, "
                "upper(travel_window) - 1 AS end_date, quorum_pct, status, created_at",
                (organizer_id, title, start_date, end_date, quorum_pct),
            )
            trip = cur.fetchone()
            cur.execute(
                "INSERT INTO trip_member (trip_id, user_id, role, budget_ceiling, joining_city) "
                "VALUES (%s, %s, 'ORGANIZER', %s, %s)",
                (trip["trip_id"], organizer_id, budget_ceiling, joining_city),
            )
            conn.commit()
            return trip


def get_trip_detail(trip_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT t.trip_id, t.organizer_id, u.full_name AS organizer_name, t.title, "
                "lower(t.travel_window) AS start_date, upper(t.travel_window) - 1 AS end_date, "
                "t.quorum_pct, t.status, t.created_at "
                "FROM trip t JOIN app_user u ON u.user_id = t.organizer_id "
                "WHERE t.trip_id = %s",
                (trip_id,),
            )
            trip = cur.fetchone()
            if not trip:
                return None

            cur.execute(
                "SELECT tm.trip_id, tm.user_id, u.full_name, u.email, tm.role, tm.budget_ceiling, tm.joining_city, tm.joined_at "
                "FROM trip_member tm JOIN app_user u ON u.user_id = tm.user_id "
                "WHERE tm.trip_id = %s ORDER BY tm.role DESC, tm.user_id ASC",
                (trip_id,),
            )
            members = cur.fetchall()

            cur.execute(
                "SELECT mc.*, u.full_name "
                "FROM member_constraint mc JOIN app_user u ON u.user_id = mc.user_id "
                "WHERE mc.trip_id = %s ORDER BY mc.constraint_id DESC",
                (trip_id,),
            )
            constraints = cur.fetchall()
            return {"trip": trip, "members": members, "constraints": constraints}


def get_trip(trip_id: int) -> dict[str, Any] | None:
    detail = get_trip_detail(trip_id)
    if not detail:
        return None
    trip_dict = dict(detail.get("trip") or {})
    trip_dict["members"] = detail.get("members", [])
    trip_dict["constraints"] = detail.get("constraints", [])
    return trip_dict


def add_member(trip_id: int, user_id: int, role: str, budget_ceiling: float, joining_city: str) -> dict[str, Any]:
    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO trip_member (trip_id, user_id, role, budget_ceiling, joining_city) "
                    "VALUES (%s, %s, %s, %s, %s) RETURNING *",
                    (trip_id, user_id, role, budget_ceiling, joining_city),
                )
                row = cur.fetchone()
                conn.commit()
                return row
    except Exception:
        from app.repositories.user_repo import list_users
        users = list_users()
        user_match = next((u for u in users if u["user_id"] == user_id), None)
        full_name = user_match["full_name"] if user_match else f"Traveler #{user_id}"
        email = user_match["email"] if user_match else f"user_{user_id}@yatra.local"

        existing = next((m for m in _LIVE_MEMBERS_STORE if m["user_id"] == user_id), None)
        if existing:
            return existing

        new_row = {
            "trip_id": trip_id,
            "user_id": user_id,
            "full_name": full_name,
            "email": email,
            "role": role,
            "budget_ceiling": float(budget_ceiling),
            "joining_city": joining_city,
            "joined_at": "2026-11-23T12:00:00Z",
        }
        _LIVE_MEMBERS_STORE.append(new_row)
        return new_row


def remove_member(trip_id: int, user_id: int) -> bool:
    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM trip_member WHERE trip_id = %s AND user_id = %s",
                    (trip_id, user_id),
                )
                cur.execute(
                    "DELETE FROM member_constraint WHERE trip_id = %s AND user_id = %s",
                    (trip_id, user_id),
                )
                conn.commit()
                return True
    except Exception:
        global _LIVE_MEMBERS_STORE
        _LIVE_MEMBERS_STORE = [m for m in _LIVE_MEMBERS_STORE if m["user_id"] != user_id]
        return True



def add_constraint(trip_id: int, user_id: int, kind: str, value: dict[str, Any], is_hard: bool) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO member_constraint (trip_id, user_id, kind, value, is_hard) "
                "VALUES (%s, %s, %s, %s::jsonb, %s) RETURNING *",
                (trip_id, user_id, kind, json.dumps(value), is_hard),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def ensure_trip_for_conversation(conversation: dict[str, Any], actor_user_id: int) -> int:
    """Lazily creates and links a PostgreSQL trip for a GROUP chat conversation that lacks trip_id."""
    if conversation.get("trip_id"):
        return int(conversation["trip_id"])
    conv_id = int(conversation["conversation_id"])
    start = date.today() + timedelta(days=14)
    end = start + timedelta(days=3)
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trip_id, title, created_by FROM chat_conversation WHERE conversation_id = %s FOR UPDATE",
                (conv_id,),
            )
            conv_row = cur.fetchone()
            if not conv_row:
                raise ValueError(f"Conversation {conv_id} not found")
            if conv_row.get("trip_id"):
                return int(conv_row["trip_id"])

            cur.execute(
                "SELECT user_id, role FROM chat_member WHERE conversation_id = %s "
                "ORDER BY CASE WHEN role = 'OWNER' THEN 0 ELSE 1 END, user_id ASC",
                (conv_id,),
            )
            chat_members = cur.fetchall()
            organizer_id = (
                int(chat_members[0]["user_id"])
                if chat_members
                else int(conv_row.get("created_by") or actor_user_id)
            )
            cur.execute(
                "INSERT INTO trip (organizer_id, title, travel_window, quorum_pct, status) "
                "VALUES (%s, %s, daterange(%s, %s, '[]'), 60, 'PROPOSED') RETURNING trip_id",
                (organizer_id, conv_row["title"] or "Group Trip", start, end),
            )
            trip_id = int(cur.fetchone()["trip_id"])
            for cm in chat_members:
                uid = int(cm["user_id"])
                t_role = "ORGANIZER" if (cm.get("role") in ("OWNER", "ADMIN") or uid == organizer_id) else "MEMBER"
                cur.execute(
                    "INSERT INTO trip_member (trip_id, user_id, role, budget_ceiling, joining_city) "
                    "VALUES (%s, %s, %s, 25000.00, 'Bengaluru') ON CONFLICT DO NOTHING",
                    (trip_id, uid, t_role),
                )
            cur.execute(
                "UPDATE chat_conversation SET trip_id = %s, updated_at = NOW() WHERE conversation_id = %s",
                (trip_id, conv_id),
            )
            conn.commit()
            return trip_id


def update_trip_preferences(
    trip_id: int,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    budget_ceiling: float | None = None,
) -> None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            if start_date is not None:
                eff_end = end_date if (end_date and end_date >= start_date) else (start_date + timedelta(days=3))
                cur.execute(
                    "UPDATE trip SET travel_window = daterange(%s, %s, '[]') WHERE trip_id = %s",
                    (start_date, eff_end, trip_id),
                )
            if budget_ceiling is not None and float(budget_ceiling) > 0:
                cur.execute(
                    "UPDATE trip_member SET budget_ceiling = %s WHERE trip_id = %s",
                    (round(float(budget_ceiling), 2), trip_id),
                )
            conn.commit()


def get_grouped_overview(actor_user_id: int) -> list[dict[str, Any]]:
    """Return every trip the user belongs to, paired with its own itineraries, proposals, payments, sagas, holds, and expenses."""
    trips = list_trips(actor_user_id)
    if not trips:
        return []

    trip_map: dict[int, dict[str, Any]] = {}
    for t in trips:
        tid = int(t["trip_id"])
        trip_map[tid] = {
            **t,
            "itineraries": [],
            "proposals": [],
            "sagas": [],
            "holds": [],
            "payments": [],
            "total_captured_inr": 0.0,
            "total_refunded_inr": 0.0,
            "expense_total_inr": 0.0,
            "expense_count": 0,
            "can_view_payments": False,
        }

    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                # 1. Itineraries + cost/leg count per trip
                cur.execute(
                    "SELECT i.itinerary_id, i.trip_id, i.version, i.status, i.summary, i.created_at, "
                    "COUNT(il.leg_id) AS leg_count, "
                    "COALESCE(SUM(il.est_cost_inr), 0)::float8 AS total_cost_inr "
                    "FROM itinerary i "
                    "LEFT JOIN itinerary_leg il ON il.itinerary_id = i.itinerary_id "
                    "GROUP BY i.itinerary_id "
                    "ORDER BY i.trip_id DESC, i.version DESC"
                )
                for row in cur.fetchall():
                    bucket = trip_map.get(int(row["trip_id"]))
                    if bucket:
                        bucket["itineraries"].append(row)

                # 2. Proposals + vote tallies per trip
                cur.execute(
                    "SELECT p.proposal_id, p.trip_id, p.itinerary_id, p.closed, i.version AS itinerary_version, "
                    "i.summary AS itinerary_summary, i.status AS itinerary_status, "
                    "COUNT(*) FILTER (WHERE v.choice = 'APPROVE') AS approve_count, "
                    "COUNT(*) FILTER (WHERE v.choice = 'REJECT') AS reject_count "
                    "FROM proposal p "
                    "JOIN itinerary i ON i.itinerary_id = p.itinerary_id "
                    "LEFT JOIN vote v ON v.proposal_id = p.proposal_id "
                    "GROUP BY p.proposal_id, i.itinerary_id "
                    "ORDER BY p.proposal_id DESC"
                )
                for row in cur.fetchall():
                    bucket = trip_map.get(int(row["trip_id"]))
                    if bucket:
                        bucket["proposals"].append(row)

                # 3. Booking sagas per trip
                cur.execute(
                    "SELECT bs.saga_id, bs.itinerary_id, bs.state, bs.started_at, bs.finished_at, "
                    "i.trip_id, i.version AS itinerary_version "
                    "FROM booking_saga bs "
                    "JOIN itinerary i ON i.itinerary_id = bs.itinerary_id "
                    "ORDER BY bs.saga_id DESC"
                )
                for row in cur.fetchall():
                    bucket = trip_map.get(int(row["trip_id"]))
                    if bucket:
                        bucket["sagas"].append(row)

                # 4. Ticket holds linked to each trip via itinerary_leg
                cur.execute(
                    "SELECT sh.hold_id, sh.slot_id, sh.leg_id, sh.seats, sh.state, sh.created_at, "
                    "cs.circuit, p.name AS poi_name, p.city AS poi_city, i.trip_id "
                    "FROM slot_hold sh "
                    "JOIN capacity_slot cs ON cs.slot_id = sh.slot_id "
                    "JOIN poi p ON p.poi_id = cs.poi_id "
                    "JOIN itinerary_leg il ON il.leg_id = sh.leg_id "
                    "JOIN itinerary i ON i.itinerary_id = il.itinerary_id "
                    "ORDER BY sh.hold_id DESC"
                )
                for row in cur.fetchall():
                    bucket = trip_map.get(int(row["trip_id"]))
                    if bucket:
                        bucket["holds"].append(row)

                # 5. Expense totals per trip
                cur.execute(
                    "SELECT trip_id, COUNT(*) AS expense_count, "
                    "COALESCE(SUM(amount * fx_to_inr), 0)::float8 AS expense_total_inr "
                    "FROM expense GROUP BY trip_id"
                )
                for row in cur.fetchall():
                    bucket = trip_map.get(int(row["trip_id"]))
                    if bucket:
                        bucket["expense_count"] = int(row["expense_count"])
                        bucket["expense_total_inr"] = round(float(row["expense_total_inr"]), 2)

                # 6. Payments per trip (scoped to trips the signed-in user belongs to)
                if actor_user_id is not None:
                    cur.execute(
                        "SELECT trip_id FROM trip_member WHERE user_id = %s",
                        (int(actor_user_id),),
                    )
                    member_trip_ids = {int(r["trip_id"]) for r in cur.fetchall()}
                    for tid in member_trip_ids:
                        if tid in trip_map:
                            trip_map[tid]["can_view_payments"] = True
                    if member_trip_ids:
                        cur.execute(
                            "SELECT p.payment_id, p.trip_id, p.user_id, u.full_name AS payer_name, "
                            "p.itinerary_id, p.purpose, p.payment_method, p.razorpay_order_id, "
                            "p.razorpay_payment_id, p.amount_inr::float8 AS amount_inr, p.status, p.created_at "
                            "FROM payment p JOIN app_user u ON u.user_id = p.user_id "
                            "WHERE p.trip_id = ANY(%s) ORDER BY p.created_at DESC, p.payment_id DESC",
                            (list(member_trip_ids),),
                        )
                        for row in cur.fetchall():
                            bucket = trip_map.get(int(row["trip_id"]))
                            if not bucket:
                                continue
                            bucket["payments"].append(row)
                            if row["status"] == "CAPTURED":
                                bucket["total_captured_inr"] = round(
                                    bucket["total_captured_inr"] + float(row["amount_inr"]), 2
                                )
                            elif row["status"] == "REFUNDED":
                                bucket["total_refunded_inr"] = round(
                                    bucket["total_refunded_inr"] + float(row["amount_inr"]), 2
                                )
    except Exception:
        pass

    return list(trip_map.values())
