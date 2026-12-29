import json
import math
from datetime import datetime
from typing import Any

from app.core.db import get_pg_conn
from app.repositories import trip_repo, voting_repo


def list_trip_itineraries(trip_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM itinerary WHERE trip_id = %s ORDER BY version DESC", (trip_id,))
            itins = cur.fetchall()
            for it in itins:
                cur.execute(
                    "SELECT il.leg_id, il.itinerary_id, il.poi_id, il.slot_id, il.seq, il.kind, il.title, "
                    "lower(il.span) AS span_start, upper(il.span) AS span_end, il.est_cost_inr, il.supplier_meta, "
                    "COALESCE(json_agg(json_build_object('user_id', u.user_id, 'full_name', u.full_name)) "
                    "FILTER (WHERE u.user_id IS NOT NULL), '[]') AS participants "
                    "FROM itinerary_leg il "
                    "LEFT JOIN leg_participant lp ON lp.leg_id = il.leg_id "
                    "LEFT JOIN app_user u ON u.user_id = lp.user_id "
                    "WHERE il.itinerary_id = %s "
                    "GROUP BY il.leg_id ORDER BY lower(il.span), il.seq",
                    (it["itinerary_id"],),
                )
                it["legs"] = cur.fetchall()
            return itins


def get_itinerary(itinerary_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM itinerary WHERE itinerary_id = %s", (itinerary_id,))
            itin = cur.fetchone()
            if not itin:
                return None
            cur.execute("SELECT * FROM itinerary_leg WHERE itinerary_id = %s ORDER BY lower(span), seq", (itinerary_id,))
            itin["legs"] = cur.fetchall()
            return itin


def create_itinerary(trip_id: int, summary: str) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            trip_repo.ensure_open(cur, trip_id)
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM itinerary WHERE trip_id = %s",
                (trip_id,),
            )
            ver = cur.fetchone()["next_ver"]
            cur.execute(
                "INSERT INTO itinerary (trip_id, version, status, summary) "
                "VALUES (%s, %s, 'DRAFT', %s) RETURNING *",
                (trip_id, ver, summary),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def add_leg_with_participants(
    itinerary_id: int,
    poi_id: int | None,
    slot_id: int | None,
    kind: str,
    title: str,
    span_start: datetime,
    span_end: datetime,
    est_cost_inr: float,
    supplier_meta: dict[str, Any],
    participant_ids: list[int],
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            voting_repo.reopen_after_edit(cur, itinerary_id)
            cur.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM itinerary_leg WHERE itinerary_id = %s",
                (itinerary_id,),
            )
            seq = cur.fetchone()["next_seq"]
            cur.execute(
                "INSERT INTO itinerary_leg "
                "(itinerary_id, poi_id, slot_id, seq, kind, title, span, est_cost_inr, supplier_meta) "
                "VALUES (%s, %s, %s, %s, %s, %s, tstzrange(%s, %s), %s, %s::jsonb) "
                "RETURNING leg_id, itinerary_id, poi_id, slot_id, seq, kind, title, "
                "lower(span) AS span_start, upper(span) AS span_end, est_cost_inr, supplier_meta",
                (
                    itinerary_id,
                    poi_id,
                    slot_id,
                    seq,
                    kind,
                    title,
                    span_start,
                    span_end,
                    est_cost_inr,
                    json.dumps(supplier_meta),
                ),
            )
            leg = cur.fetchone()
            for uid in participant_ids:
                cur.execute(
                    "INSERT INTO leg_participant (leg_id, user_id) VALUES (%s, %s)",
                    (leg["leg_id"], uid),
                )
            conn.commit()
            return leg


def add_leg_participant(leg_id: int, user_id: int) -> dict[str, Any]:
    with get_pg_conn() as conn:
        row = conn.execute(
            "INSERT INTO leg_participant (leg_id, user_id) VALUES (%s, %s) RETURNING leg_id, user_id, trip_id",
            (leg_id, user_id),
        ).fetchone()
        conn.commit()
        return row


def get_leg(leg_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT leg_id, itinerary_id, poi_id, slot_id, seq, kind, title, "
                "lower(span) AS span_start, upper(span) AS span_end, est_cost_inr, supplier_meta "
                "FROM itinerary_leg WHERE leg_id = %s",
                (leg_id,),
            )
            return cur.fetchone()


def update_leg(leg_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT leg_id, itinerary_id, poi_id, slot_id, seq, kind, title, "
                "lower(span) AS span_start, upper(span) AS span_end, est_cost_inr, supplier_meta "
                "FROM itinerary_leg WHERE leg_id = %s",
                (leg_id,),
            )
            existing = cur.fetchone()
            if not existing:
                return None
            sets: list[str] = []
            params: list[Any] = []
            for key in ("poi_id", "slot_id", "kind", "title", "est_cost_inr"):
                if key in fields:
                    sets.append(f"{key} = %s")
                    params.append(fields[key])
            if "supplier_meta" in fields:
                sets.append("supplier_meta = %s::jsonb")
                params.append(json.dumps(fields["supplier_meta"]))
            if "span_start" in fields or "span_end" in fields:
                s_start = fields.get("span_start") or existing["span_start"]
                s_end = fields.get("span_end") or existing["span_end"]
                sets.append("span = tstzrange(%s, %s)")
                params.extend([s_start, s_end])
            if not sets:
                return existing
            voting_repo.reopen_after_edit(cur, existing["itinerary_id"])
            params.append(leg_id)
            cur.execute(
                f"UPDATE itinerary_leg SET {', '.join(sets)} WHERE leg_id = %s "
                "RETURNING leg_id, itinerary_id, poi_id, slot_id, seq, kind, title, "
                "lower(span) AS span_start, upper(span) AS span_end, est_cost_inr, supplier_meta",
                tuple(params),
            )
            updated = cur.fetchone()
            conn.commit()
            return updated


def delete_leg(leg_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT itinerary_id FROM itinerary_leg WHERE leg_id = %s", (leg_id,))
            found = cur.fetchone()
            if not found:
                return None
            voting_repo.reopen_after_edit(cur, found["itinerary_id"])
            # Release any active holds linked to this leg first so slot_sync trigger frees seats
            cur.execute(
                "UPDATE slot_hold SET state = 'RELEASED' "
                "WHERE leg_id = %s AND state = 'HELD'",
                (leg_id,),
            )
            cur.execute(
                "DELETE FROM itinerary_leg WHERE leg_id = %s "
                "RETURNING leg_id, itinerary_id, title, kind",
                (leg_id,),
            )
            deleted = cur.fetchone()
            conn.commit()
            return deleted


def pick_active_itinerary(itins: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The plan that counts right now: booked, else approved, else the newest version."""
    for status in ("CONFIRMED", "APPROVED"):
        match = next((i for i in itins if i.get("status") == status), None)
        if match:
            return match
    return itins[0] if itins else None


def get_trip_plan_snapshot(trip_id: int) -> dict[str, Any]:
    """Consolidated trip plan state: active itinerary, legs, holds, group acceptance, and readiness."""
    from app.repositories import inventory_repo

    trip_data = trip_repo.get_trip_detail(trip_id) or {}
    trip = trip_data.get("trip") or trip_repo.get_trip(trip_id) or {"trip_id": trip_id, "title": f"Trip #{trip_id}"}
    members = trip_data.get("members") or []
    member_count = len(members)
    budget_ceilings = [float(m["budget_ceiling"]) for m in members if m.get("budget_ceiling") is not None]
    if trip.get("group_budget_inr"):
        group_budget_ceiling = float(trip["group_budget_inr"])
    else:
        # Costs are split equally, so the tightest personal ceiling limits the whole group.
        group_budget_ceiling = min(budget_ceilings) * max(1, member_count) if budget_ceilings else None

    itins = list_trip_itineraries(trip_id)
    active_itin = pick_active_itinerary(itins)
    legs = active_itin.get("legs", []) if active_itin else []

    all_holds = inventory_repo.list_trip_holds(trip_id)
    leg_ids = {int(l["leg_id"]) for l in legs if l.get("leg_id")}
    with get_pg_conn() as conn:
        trip_hold_ids = {
            int(r["hold_id"])
            for r in conn.execute(
                "SELECT hold_id FROM chat_plan_action WHERE trip_id = %s AND hold_id IS NOT NULL", (trip_id,)
            ).fetchall()
        }
    leg_holds = [
        h for h in all_holds
        if (h.get("leg_id") and int(h["leg_id"]) in leg_ids) or int(h["hold_id"]) in trip_hold_ids
    ]
    active_holds = [h for h in leg_holds if h.get("state") in ("HELD", "CONFIRMED")]

    proposals = voting_repo.list_proposals(trip_id) or []
    active_prop = None
    if active_itin:
        active_prop = next((p for p in proposals if int(p["itinerary_id"]) == int(active_itin["itinerary_id"])), None)

    votes = active_prop.get("votes", []) if active_prop else []
    approve_count = sum(1 for v in votes if v.get("choice") == "APPROVE")
    reject_count = sum(1 for v in votes if v.get("choice") == "REJECT")
    all_members_accepted = bool(
        member_count > 0 and active_prop and approve_count >= member_count and reject_count == 0
    )
    required_votes = int(active_prop["required_votes"]) if active_prop else math.ceil(
        member_count * float(trip.get("quorum_pct") or 100) / 100
    )
    quorum_met = bool(active_prop and approve_count >= required_votes)

    total_cost_inr = round(sum(float(l.get("est_cost_inr") or 0) for l in legs), 2)
    spots_count = sum(1 for l in legs if l.get("kind") in ("ATTRACTION", "ACTIVITY"))
    slot_linked_count = sum(1 for l in legs if l.get("slot_id"))

    itin_status = active_itin.get("status") if active_itin else "NONE"
    if not active_itin or not legs:
        approval_status = "NONE"
        next_step = "Draft a trip plan or add spots with @copilot."
    elif itin_status == "CONFIRMED":
        approval_status = "CONFIRMED"
        next_step = "Trip plan is confirmed and booked."
    elif itin_status == "APPROVED":
        approval_status = "APPROVED"
        next_step = "The group approved this plan. Pay to book it."
    elif quorum_met:
        approval_status = "QUORUM_MET"
        next_step = "Enough members approved. Press Finish vote to lock it in."
    elif active_prop:
        approval_status = "VOTING"
        if member_count - reject_count < required_votes:
            next_step = f"{reject_count} member(s) rejected this plan. Change it and vote again."
        else:
            next_step = f"Waiting for {required_votes - approve_count} more approval(s) ({approve_count} of {required_votes} needed)."
    else:
        approval_status = "DRAFT"
        next_step = "Start a vote when the plan looks good."

    return {
        "trip": trip,
        "members": members,
        "member_count": member_count,
        "group_budget_ceiling": group_budget_ceiling,
        "active_itinerary": active_itin,
        "proposals": proposals,
        "active_proposal": active_prop,
        "holds": leg_holds,
        "readiness": {
            "has_itinerary": bool(active_itin),
            "itinerary_status": itin_status,
            "leg_count": len(legs),
            "spots_count": spots_count,
            "slot_linked_count": slot_linked_count,
            "active_holds_count": len(active_holds),
            "total_cost_inr": total_cost_inr,
            "member_count": member_count,
            "approve_count": approve_count,
            "reject_count": reject_count,
            "all_members_accepted": all_members_accepted,
            "required_votes": required_votes,
            "quorum_met": quorum_met,
            "approval_status": approval_status,
            "is_bookable": itin_status in ("APPROVED", "CONFIRMED"),
            "next_step": next_step,
        },
    }

