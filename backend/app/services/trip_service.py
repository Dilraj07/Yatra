from typing import Any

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


def _require_member(trip_id: int, actor_user_id: int | None) -> dict[str, Any]:
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail:
        raise NotFoundError(f"Trip {trip_id} not found")
    if actor_user_id is not None:
        members = detail.get("members") or []
        if not any(int(m["user_id"]) == int(actor_user_id) for m in members):
            raise DomainError("Only trip members can modify this trip.")
    return detail


def add_member(trip_id: int, payload: MemberAdd, actor_user_id: int | None = None) -> dict[str, Any]:
    _require_member(trip_id, actor_user_id)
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
    _require_member(trip_id, actor_user_id)
    return trip_repo.add_constraint(
        trip_id=trip_id,
        user_id=payload.user_id,
        kind=payload.kind,
        value=payload.value,
        is_hard=payload.is_hard,
    )
