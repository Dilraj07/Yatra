import math
from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.repositories import trip_repo


def list_proposals(trip_id: int) -> list[dict[str, Any]] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT t.quorum_pct, (SELECT COUNT(*) FROM trip_member WHERE trip_id = t.trip_id) AS member_count "
                "FROM trip t WHERE t.trip_id = %s",
                (trip_id,),
            )
            tinfo = cur.fetchone()
            if not tinfo:
                return None

            required_votes = math.ceil((tinfo["member_count"] * tinfo["quorum_pct"]) / 100.0) if tinfo["member_count"] else 1
            cur.execute(
                "SELECT p.proposal_id, p.trip_id, p.itinerary_id, i.version AS itinerary_version, "
                "i.status AS itinerary_status, i.summary AS itinerary_summary, p.status, "
                "lower(p.voting_window) AS window_start, upper(p.voting_window) AS window_end, "
                "u.full_name AS raised_by_name "
                "FROM proposal p "
                "JOIN itinerary i ON i.itinerary_id = p.itinerary_id "
                "JOIN app_user u ON u.user_id = p.raised_by "
                "WHERE p.trip_id = %s ORDER BY p.proposal_id DESC",
                (trip_id,),
            )
            proposals = cur.fetchall()
            for prop in proposals:
                cur.execute(
                    "SELECT v.user_id, u.full_name, v.choice, v.cast_at "
                    "FROM vote v JOIN app_user u ON u.user_id = v.user_id "
                    "WHERE v.proposal_id = %s ORDER BY v.cast_at ASC",
                    (prop["proposal_id"],),
                )
                votes = cur.fetchall()
                approve_count = sum(1 for v in votes if v["choice"] == "APPROVE")
                prop["votes"] = votes
                prop["approve_count"] = approve_count
                prop["required_votes"] = required_votes
                prop["member_count"] = tinfo["member_count"]
                prop["quorum_pct"] = tinfo["quorum_pct"]
                prop["quorum_met"] = approve_count >= required_votes
            return proposals


def create_proposal(trip_id: int, itinerary_id: int, raised_by: int) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT i.status, EXISTS (SELECT 1 FROM itinerary_leg l WHERE l.itinerary_id = i.itinerary_id) AS has_legs "
                "FROM itinerary i WHERE i.itinerary_id = %s FOR UPDATE",
                (itinerary_id,),
            )
            itin = cur.fetchone()
            if not itin:
                raise NotFoundError("Itinerary not found.")
            if itin["status"] in ("APPROVED", "CONFIRMED"):
                raise ConflictError(f"This plan is already {itin['status'].lower()}.")
            if not itin["has_legs"]:
                raise DomainError("Add at least one activity before asking the group to vote.")
            trip_repo.ensure_open(cur, trip_id)
            # A lapsed vote must not block a new one.
            cur.execute(
                "UPDATE proposal SET status = 'EXPIRED' "
                "WHERE itinerary_id = %s AND status = 'OPEN' AND upper(voting_window) <= NOW()",
                (itinerary_id,),
            )
            cur.execute(
                "SELECT proposal_id, trip_id, itinerary_id, status FROM proposal "
                "WHERE trip_id = %s AND itinerary_id = %s AND status = 'OPEN' "
                "ORDER BY proposal_id DESC LIMIT 1",
                (trip_id, itinerary_id),
            )
            row = cur.fetchone()
            if not row:
                cur.execute("UPDATE itinerary SET status = 'PROPOSED' WHERE itinerary_id = %s", (itinerary_id,))
                cur.execute(
                    "INSERT INTO proposal (trip_id, itinerary_id, raised_by, status) "
                    "VALUES (%s, %s, %s, 'OPEN') RETURNING proposal_id, trip_id, itinerary_id, status",
                    (trip_id, itinerary_id, raised_by),
                )
                row = cur.fetchone()
            conn.commit()
            return row


def upsert_vote(proposal_id: int, user_id: int, choice: str) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status, upper(voting_window) <= NOW() AS lapsed FROM proposal WHERE proposal_id = %s FOR SHARE",
                (proposal_id,),
            )
            proposal = cur.fetchone()
            if not proposal:
                raise NotFoundError("Proposal not found.")
            if proposal["status"] == "PASSED":
                raise ConflictError("Voting is closed: the group already approved this plan.")
            if proposal["status"] != "OPEN" or proposal["lapsed"]:
                raise ConflictError("Voting on this plan has ended. Send it for approval again.")
            cur.execute(
                "INSERT INTO vote (proposal_id, user_id, choice) VALUES (%s, %s, %s) "
                "ON CONFLICT (proposal_id, user_id) DO UPDATE SET choice = EXCLUDED.choice, cast_at = NOW() "
                "RETURNING proposal_id, user_id, choice, cast_at",
                (proposal_id, user_id, choice),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def approve_itinerary(itinerary_id: int, actor_user_id: int, *, trip_id: int | None = None) -> dict[str, Any] | None:
    """Mark a plan APPROVED. The deferred quorum trigger decides at COMMIT whether that is allowed."""
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM itinerary WHERE itinerary_id = %s FOR UPDATE", (itinerary_id,))
            itin = cur.fetchone()
            if not itin or (trip_id is not None and itin["trip_id"] != trip_id):
                return None
            trip = cur.execute("SELECT organizer_id FROM trip WHERE trip_id = %s", (itin["trip_id"],)).fetchone()
            if trip["organizer_id"] != actor_user_id:
                raise DomainError("Only the trip organizer can finish the vote.", status_code=403)
            if itin["status"] == "APPROVED":
                return itin
            if itin["status"] == "CONFIRMED":
                raise ConflictError("This plan is already booked.")
            trip_repo.ensure_open(cur, itin["trip_id"])
            _supersede_other_versions(cur, itin["trip_id"], itinerary_id)
            cur.execute("UPDATE itinerary SET status = 'APPROVED' WHERE itinerary_id = %s RETURNING *", (itinerary_id,))
            itin = cur.fetchone()
            cur.execute(
                "UPDATE proposal SET status = 'PASSED' WHERE itinerary_id = %s AND status = 'OPEN'",
                (itinerary_id,),
            )
            cur.execute(
                "UPDATE trip SET status = 'APPROVED' WHERE trip_id = %s AND status <> 'CONFIRMED'", (itin["trip_id"],)
            )
            conn.commit()
            return itin


def _supersede_other_versions(cur: Any, trip_id: int, itinerary_id: int) -> None:
    """Only one version of a trip's plan can be the approved one."""
    cur.execute(
        "SELECT i.version, i.status, EXISTS (SELECT 1 FROM payment p WHERE p.itinerary_id = i.itinerary_id "
        "AND p.status = 'CAPTURED') AS paid FROM itinerary i "
        "WHERE i.trip_id = %s AND i.itinerary_id <> %s AND i.status IN ('APPROVED', 'CONFIRMED')",
        (trip_id, itinerary_id),
    )
    for other in cur.fetchall():
        if other["status"] == "CONFIRMED":
            raise ConflictError(f"Version {other['version']} of this trip is already booked.")
        if other["paid"]:
            raise ConflictError(f"Members have paid towards version {other['version']}. Refund those payments first.")
    cur.execute(
        "UPDATE itinerary SET status = 'DRAFT' WHERE trip_id = %s AND itinerary_id <> %s AND status = 'APPROVED'",
        (trip_id, itinerary_id),
    )


def reopen_after_edit(cur: Any, itinerary_id: int) -> bool:
    """Call before changing a plan's legs, in the same transaction.

    Votes are for the plan as members saw it, so an edit clears them. Returns True if it did.
    """
    cur.execute("SELECT status, trip_id FROM itinerary WHERE itinerary_id = %s FOR UPDATE", (itinerary_id,))
    itin = cur.fetchone()
    if not itin:
        raise NotFoundError("Itinerary not found.")
    trip_repo.ensure_open(cur, itin["trip_id"])
    if itin["status"] == "CONFIRMED":
        raise ConflictError("This plan is booked, so it can no longer be changed.")
    if itin["status"] not in ("PROPOSED", "APPROVED"):
        return False
    cur.execute("SELECT 1 FROM payment WHERE itinerary_id = %s AND status = 'CAPTURED' LIMIT 1", (itinerary_id,))
    if cur.fetchone():
        raise ConflictError("Members have already paid towards this plan. Refund those payments before changing it.")
    cur.execute(
        "DELETE FROM vote v USING proposal p WHERE p.proposal_id = v.proposal_id AND p.itinerary_id = %s",
        (itinerary_id,),
    )
    cleared = cur.rowcount > 0
    cur.execute(
        "UPDATE proposal SET status = 'OPEN', voting_window = tstzrange(NOW(), NOW() + INTERVAL '72 hours') "
        "WHERE proposal_id = (SELECT MAX(proposal_id) FROM proposal WHERE itinerary_id = %s)",
        (itinerary_id,),
    )
    if itin["status"] == "APPROVED":
        cur.execute("UPDATE itinerary SET status = 'PROPOSED' WHERE itinerary_id = %s", (itinerary_id,))
        cur.execute("UPDATE trip SET status = 'PROPOSED' WHERE trip_id = %s AND status = 'APPROVED'", (itin["trip_id"],))
    return cleared
