from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import DomainError, NotFoundError
from app.repositories import trip_repo
from app.schemas.trip import ConstraintAdd, MemberAdd, TripCreate


def create_trip(organizer_id: int, payload: TripCreate) -> dict[str, Any]:
    if payload.end_date < payload.start_date:
        raise DomainError("end_date must be on or after start_date")
    return trip_repo.create_trip_with_organizer(
        organizer_id=organizer_id,
        title=payload.title.strip(),
        start_date=payload.start_date,
        end_date=payload.end_date,
        quorum_pct=payload.quorum_pct,
        budget_ceiling=payload.organizer_budget_ceiling,
        joining_city=payload.organizer_joining_city.strip(),
    )


def get_trip(trip_id: int) -> dict[str, Any]:
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail:
        raise NotFoundError(f"Trip {trip_id} not found")
    return detail


def require_trip_member(trip_id: int, user: dict) -> int:
    user_id = int(user.get("user_id") or user["sub"])
    if not trip_repo.is_trip_member(trip_id, user_id):
        raise NotFoundError("Trip not found in your trips.")
    return user_id


def require_itinerary_member(itinerary_id: int | None, user: dict, *, leg_id: int | None = None, trip_id: int | None = None) -> int:
    with get_pg_conn() as conn:
        if leg_id is not None:
            row = conn.execute(
                "SELECT i.trip_id FROM itinerary i JOIN itinerary_leg l USING (itinerary_id) WHERE l.leg_id = %s",
                (leg_id,),
            ).fetchone()
        else:
            row = conn.execute("SELECT trip_id FROM itinerary WHERE itinerary_id = %s", (itinerary_id,)).fetchone()
    if not row or (trip_id is not None and row["trip_id"] != trip_id):
        raise NotFoundError("Itinerary or leg not found.")
    return require_trip_member(row["trip_id"], user)


def _require_member(trip_id: int, actor_user_id: int | None) -> dict[str, Any]:
    if actor_user_id is not None:
        require_trip_member(trip_id, {"user_id": actor_user_id})
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail:
        raise NotFoundError(f"Trip {trip_id} not found")
    return detail


def add_member(trip_id: int, payload: MemberAdd, actor_user_id: int | None = None) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    if actor_user_id is not None and payload.role == "ORGANIZER":
        org_id = int(detail.get("trip", {}).get("organizer_id") or 0)
        if org_id != int(actor_user_id):
            raise DomainError("Only the trip organizer can add another organizer.")
    return trip_repo.add_member(
        trip_id=trip_id,
        user_id=payload.user_id,
        role=payload.role,
        budget_ceiling=payload.budget_ceiling,
        joining_city=payload.joining_city.strip(),
    )


def remove_member(trip_id: int, user_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    trip_row = detail.get("trip", {})
    if trip_row.get("organizer_id") == user_id:
        raise DomainError("Cannot remove the trip organizer from the trip.")
    if actor_user_id is not None and int(trip_row.get("organizer_id") or 0) != int(actor_user_id) and int(actor_user_id) != int(user_id):
        raise DomainError("Only the trip organizer or the member themselves can remove this member.")
    trip_repo.remove_member(trip_id, user_id)
    return {"status": "success", "message": f"Member {user_id} removed from trip {trip_id}"}


def add_constraint(trip_id: int, payload: ConstraintAdd, actor_user_id: int | None = None) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    if actor_user_id is not None:
        org_id = int(detail.get("trip", {}).get("organizer_id") or 0)
        if int(payload.user_id) != int(actor_user_id) and org_id != int(actor_user_id):
            raise DomainError("You can only set constraints for yourself unless you are the trip organizer.")
    return trip_repo.add_constraint(
        trip_id=trip_id,
        user_id=payload.user_id,
        kind=payload.kind,
        value=payload.value,
        is_hard=payload.is_hard,
    )
