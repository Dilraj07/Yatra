import json
from datetime import date, timedelta
from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import ConflictError, NotFoundError


def list_trips(user_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        return conn.execute(
                    "SELECT t.trip_id, t.organizer_id, u.full_name AS organizer_name, t.title, "
                    "lower(t.travel_window) AS start_date, upper(t.travel_window) - 1 AS end_date, "
                    "t.quorum_pct, t.group_budget_inr, t.status, t.created_at, "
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
                "t.quorum_pct, t.group_budget_inr, t.status, t.created_at "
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


def ensure_open(cur: Any, trip_id: int) -> None:
    """Refuse changes to a cancelled trip."""
    cur.execute("SELECT status FROM trip WHERE trip_id = %s", (trip_id,))
    row = cur.fetchone()
    if not row:
        raise NotFoundError("Trip not found.")
    if row["status"] == "CANCELLED":
        raise ConflictError("This trip was cancelled, so it can no longer be changed.")


def prepare_membership_change(cur: Any, trip_id: int) -> None:
    """Costs and quorum depend on who is in the group, so a change reopens an approved plan."""
    ensure_open(cur, trip_id)
    cur.execute("SELECT 1 FROM itinerary WHERE trip_id = %s AND status = 'CONFIRMED'", (trip_id,))
    if cur.fetchone():
        raise ConflictError("This trip is already booked. Cancel the booking before changing who is in the group.")
    cur.execute(
        "SELECT 1 FROM payment WHERE trip_id = %s AND status = 'CAPTURED' "
        "AND purpose IN ('ITINERARY_BOOKING', 'PER_MEMBER_SHARE')",
        (trip_id,),
    )
    if cur.fetchone():
        raise ConflictError("Members have already paid their share. Refund those payments before changing the group.")
    cur.execute(
        "UPDATE proposal SET status = 'OPEN', voting_window = tstzrange(NOW(), NOW() + INTERVAL '72 hours') "
        "WHERE status = 'PASSED' AND itinerary_id IN "
        "(SELECT itinerary_id FROM itinerary WHERE trip_id = %s AND status = 'APPROVED')",
        (trip_id,),
    )
    cur.execute("UPDATE itinerary SET status = 'PROPOSED' WHERE trip_id = %s AND status = 'APPROVED'", (trip_id,))
    cur.execute("UPDATE trip SET status = 'PROPOSED' WHERE trip_id = %s AND status = 'APPROVED'", (trip_id,))


def join_existing_plans(cur: Any, trip_id: int, user_id: int) -> None:
    """A new member takes part in every activity already planned."""
    cur.execute(
        "INSERT INTO leg_participant (leg_id, user_id) "
        "SELECT l.leg_id, %s FROM itinerary_leg l JOIN itinerary i USING (itinerary_id) "
        "WHERE i.trip_id = %s ON CONFLICT DO NOTHING",
        (user_id, trip_id),
    )


def add_member(trip_id: int, user_id: int, role: str, budget_ceiling: float, joining_city: str) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM app_user WHERE user_id = %s", (user_id,))
            if not cur.fetchone():
                raise NotFoundError("That person does not have a Yatra account.")
            cur.execute("SELECT 1 FROM trip_member WHERE trip_id = %s AND user_id = %s", (trip_id, user_id))
            if cur.fetchone():
                raise ConflictError("That person is already in this trip.")
            prepare_membership_change(cur, trip_id)
            cur.execute(
                "INSERT INTO trip_member (trip_id, user_id, role, budget_ceiling, joining_city) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING *",
                (trip_id, user_id, role, budget_ceiling, joining_city),
            )
            row = cur.fetchone()
            join_existing_plans(cur, trip_id, user_id)
            conn.commit()
            return row


def join_from_chat(cur: Any, trip_id: int, user_id: int) -> None:
    """Joining a trip's group chat also joins the trip, in the same transaction."""
    cur.execute("SELECT 1 FROM trip_member WHERE trip_id = %s AND user_id = %s", (trip_id, user_id))
    if cur.fetchone():
        return
    prepare_membership_change(cur, trip_id)
    cur.execute(
        "INSERT INTO trip_member (trip_id, user_id, role, budget_ceiling, joining_city) "
        "SELECT %s, user_id, 'MEMBER', 25000.00, home_city FROM app_user WHERE user_id = %s",
        (trip_id, user_id),
    )
    join_existing_plans(cur, trip_id, user_id)


def leave_trip(cur: Any, trip_id: int, user_id: int) -> bool:
    cur.execute("SELECT 1 FROM trip_member WHERE trip_id = %s AND user_id = %s", (trip_id, user_id))
    if not cur.fetchone():
        return False
    prepare_membership_change(cur, trip_id)
    cur.execute(
        "SELECT 1 FROM ledger_entry WHERE trip_id = %(t)s AND user_id = %(u)s "
        "UNION ALL SELECT 1 FROM payment WHERE trip_id = %(t)s AND user_id = %(u)s LIMIT 1",
        {"t": trip_id, "u": user_id},
    )
    if cur.fetchone():
        raise ConflictError("This member has expenses or payments on the trip, so they cannot be removed.")
    cur.execute("DELETE FROM trip_member WHERE trip_id = %s AND user_id = %s", (trip_id, user_id))
    return True


def remove_member(trip_id: int, user_id: int) -> bool:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            if not leave_trip(cur, trip_id, user_id):
                raise NotFoundError("That person is not in this trip.")
            conn.commit()
            return True


def update_trip(trip_id: int, fields: dict[str, Any]) -> None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            ensure_open(cur, trip_id)
            if {"start_date", "end_date", "quorum_pct"} & fields.keys():
                cur.execute(
                    "SELECT 1 FROM itinerary WHERE trip_id = %s AND status IN ('PROPOSED', 'APPROVED', 'CONFIRMED')",
                    (trip_id,),
                )
                if cur.fetchone():
                    raise ConflictError(
                        "A plan is already with the group for voting, so dates and the approval rule are locked."
                    )
            if "start_date" in fields:
                cur.execute(
                    "UPDATE trip SET travel_window = daterange(%s, %s, '[]') WHERE trip_id = %s",
                    (fields["start_date"], fields["end_date"], trip_id),
                )
            for column in ("title", "quorum_pct", "group_budget_inr"):
                if column in fields:
                    cur.execute(f"UPDATE trip SET {column} = %s WHERE trip_id = %s", (fields[column], trip_id))
            conn.commit()


def update_member(trip_id: int, user_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            ensure_open(cur, trip_id)
            cur.execute(
                "UPDATE trip_member SET budget_ceiling = COALESCE(%s, budget_ceiling), "
                "joining_city = COALESCE(%s, joining_city) WHERE trip_id = %s AND user_id = %s RETURNING *",
                (fields.get("budget_ceiling"), fields.get("joining_city"), trip_id, user_id),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def cancel_trip(trip_id: int) -> None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            ensure_open(cur, trip_id)
            cur.execute(
                "SELECT 1 FROM payment WHERE trip_id = %s AND status = 'CAPTURED' "
                "AND purpose IN ('ITINERARY_BOOKING', 'PER_MEMBER_SHARE')",
                (trip_id,),
            )
            if cur.fetchone():
                raise ConflictError("Refund the trip's payments before cancelling it.")
            cur.execute(
                "UPDATE slot_hold SET state = 'RELEASED' WHERE state IN ('HELD', 'CONFIRMED') AND hold_id IN ("
                "  SELECT h.hold_id FROM slot_hold h JOIN itinerary_leg l USING (leg_id) JOIN itinerary i USING (itinerary_id) WHERE i.trip_id = %(t)s "
                "  UNION SELECT hold_id FROM chat_plan_action WHERE trip_id = %(t)s AND hold_id IS NOT NULL)",
                {"t": trip_id},
            )
            cur.execute("UPDATE proposal SET status = 'EXPIRED' WHERE trip_id = %s AND status = 'OPEN'", (trip_id,))
            cur.execute("UPDATE trip SET status = 'CANCELLED' WHERE trip_id = %s", (trip_id,))
            conn.commit()


def delete_constraint(trip_id: int, constraint_id: int, user_id: int | None) -> bool:
    """Delete a preference; pass user_id to allow only that member's own."""
    with get_pg_conn() as conn:
        cur = conn.execute(
            "DELETE FROM member_constraint WHERE trip_id = %s AND constraint_id = %s "
            "AND (%s::bigint IS NULL OR user_id = %s)",
            (trip_id, constraint_id, user_id, user_id),
        )
        conn.commit()
        return cur.rowcount > 0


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
                    "SELECT %s, user_id, %s, 25000.00, home_city FROM app_user WHERE user_id = %s ON CONFLICT DO NOTHING",
                    (trip_id, t_role, uid),
                )
            # The trip trigger makes a default chat. Use the group that initiated
            # this trip as its canonical chat before either row becomes visible.
            cur.execute(
                "DELETE FROM chat_conversation WHERE trip_id = %s AND kind = 'TRIP_GROUP'",
                (trip_id,),
            )
            cur.execute(
                "UPDATE chat_conversation SET trip_id = %s, kind = 'TRIP_GROUP', updated_at = NOW() "
                "WHERE conversation_id = %s",
                (trip_id, conv_id),
            )
            conn.commit()
            return trip_id


def get_grouped_overview(actor_user_id: int) -> list[dict[str, Any]]:
    """Every trip the user belongs to, with its own plans, votes, bookings, holds, payments and expense totals."""
    groups: dict[int, dict[str, Any]] = {
        int(t["trip_id"]): {
            **t, "itineraries": [], "proposals": [], "sagas": [], "holds": [], "payments": [],
            "total_captured_inr": 0.0, "total_refunded_inr": 0.0,
            "expense_total_inr": 0.0, "expense_count": 0, "can_view_payments": True,
        }
        for t in list_trips(actor_user_id)
    }
    if not groups:
        return []

    # Only the user's own trips are ever read.
    queries = {
        "itineraries": """
            SELECT i.itinerary_id, i.trip_id, i.version, i.status, i.summary, i.created_at,
                   COUNT(il.leg_id) AS leg_count, COALESCE(SUM(il.est_cost_inr), 0)::float8 AS total_cost_inr
              FROM itinerary i LEFT JOIN itinerary_leg il USING (itinerary_id)
             WHERE i.trip_id = ANY(%s) GROUP BY i.itinerary_id ORDER BY i.trip_id DESC, i.version DESC""",
        "proposals": """
            SELECT p.proposal_id, p.trip_id, p.itinerary_id, p.status, (p.status <> 'OPEN') AS closed,
                   i.version AS itinerary_version, i.summary AS itinerary_summary, i.status AS itinerary_status,
                   COUNT(*) FILTER (WHERE v.choice = 'APPROVE') AS approve_count,
                   COUNT(*) FILTER (WHERE v.choice = 'REJECT') AS reject_count
              FROM proposal p JOIN itinerary i USING (itinerary_id) LEFT JOIN vote v USING (proposal_id)
             WHERE p.trip_id = ANY(%s) GROUP BY p.proposal_id, i.itinerary_id ORDER BY p.proposal_id DESC""",
        "sagas": """
            SELECT bs.saga_id, bs.itinerary_id, bs.state, bs.started_at, bs.finished_at,
                   i.trip_id, i.version AS itinerary_version
              FROM booking_saga bs JOIN itinerary i USING (itinerary_id)
             WHERE i.trip_id = ANY(%s) ORDER BY bs.saga_id DESC""",
        "holds": """
            SELECT sh.hold_id, sh.slot_id, sh.leg_id, sh.seats, sh.state, sh.held_until, sh.created_at,
                   cs.circuit, p.name AS poi_name, p.city AS poi_city, i.trip_id
              FROM slot_hold sh JOIN capacity_slot cs USING (slot_id) JOIN poi p USING (poi_id)
              JOIN itinerary_leg il ON il.leg_id = sh.leg_id JOIN itinerary i ON i.itinerary_id = il.itinerary_id
             WHERE i.trip_id = ANY(%s) ORDER BY sh.hold_id DESC""",
        "payments": """
            SELECT p.payment_id, p.trip_id, p.user_id, u.full_name AS payer_name, p.itinerary_id, p.purpose,
                   p.payment_method, p.razorpay_order_id, p.razorpay_payment_id,
                   p.amount_inr::float8 AS amount_inr, p.status, p.created_at
              FROM payment p JOIN app_user u USING (user_id)
             WHERE p.trip_id = ANY(%s) ORDER BY p.created_at DESC, p.payment_id DESC""",
    }
    trip_ids = list(groups)
    with get_pg_conn() as conn:
        for key, sql in queries.items():
            for row in conn.execute(sql, (trip_ids,)).fetchall():
                groups[int(row["trip_id"])][key].append(row)
        for row in conn.execute(
            "SELECT trip_id, COUNT(*) AS n, COALESCE(SUM(amount * fx_to_inr), 0)::float8 AS total "
            # Money passed between members to settle up is not spending.
            "FROM expense WHERE trip_id = ANY(%s) AND description !~ '^(Settlement payment \\(|Paid back )' GROUP BY trip_id",
            (trip_ids,),
        ).fetchall():
            groups[int(row["trip_id"])].update(expense_count=int(row["n"]), expense_total_inr=round(row["total"], 2))

    for group in groups.values():
        for status, field in (("CAPTURED", "total_captured_inr"), ("REFUNDED", "total_refunded_inr")):
            group[field] = round(sum(p["amount_inr"] for p in group["payments"] if p["status"] == status), 2)
    return list(groups.values())
