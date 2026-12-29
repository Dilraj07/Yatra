from datetime import date
from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import DomainError, NotFoundError
from app.core.timeutil import ist_today
from app.repositories import trip_repo
from app.schemas.trip import ConstraintAdd, MemberAdd, MemberUpdate, TripCreate, TripUpdate


MAX_TRIP_DAYS = 30


def check_trip_dates(start: date, end: date) -> None:
    if end < start:
        raise DomainError("end_date must be on or after start_date")
    if start < ist_today():
        raise DomainError("The trip cannot start in the past.")
    if (end - start).days >= MAX_TRIP_DAYS:
        raise DomainError(f"A trip can be at most {MAX_TRIP_DAYS} days long.")


def create_trip(organizer_id: int, payload: TripCreate) -> dict[str, Any]:
    check_trip_dates(payload.start_date, payload.end_date)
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
    if payload.role == "ORGANIZER" and actor_user_id is not None and not _is_organizer(detail, actor_user_id):
        raise DomainError("Only the trip organizer can add another organizer.", status_code=403)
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


def _is_organizer(detail: dict[str, Any], user_id: int) -> bool:
    return int((detail.get("trip") or {}).get("organizer_id") or 0) == int(user_id)


def update_trip(trip_id: int, payload: TripUpdate, actor_user_id: int) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    if not _is_organizer(detail, actor_user_id):
        raise DomainError("Only the trip organizer can change trip details.", status_code=403)
    fields = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None or k == "group_budget_inr"}
    current = detail["trip"]
    if "start_date" in fields or "end_date" in fields:
        start = fields.get("start_date") or current["start_date"]
        end = fields.get("end_date") or current["end_date"]
        if (start, end) == (current["start_date"], current["end_date"]):
            fields.pop("start_date", None)
            fields.pop("end_date", None)
        else:
            check_trip_dates(start, end)
            fields.update(start_date=start, end_date=end)
    if fields.get("quorum_pct") == current["quorum_pct"]:
        fields.pop("quorum_pct")
    trip_repo.update_trip(trip_id, fields)
    return get_trip(trip_id)


def update_my_membership(trip_id: int, payload: MemberUpdate, actor_user_id: int) -> dict[str, Any]:
    _require_member(trip_id, actor_user_id)
    return trip_repo.update_member(trip_id, actor_user_id, payload.model_dump(exclude_unset=True))


def cancel_trip(trip_id: int, actor_user_id: int) -> dict[str, Any]:
    if not _is_organizer(_require_member(trip_id, actor_user_id), actor_user_id):
        raise DomainError("Only the trip organizer can cancel the trip.", status_code=403)
    trip_repo.cancel_trip(trip_id)
    return get_trip(trip_id)


def add_constraint(trip_id: int, payload: ConstraintAdd, actor_user_id: int | None = None) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    if actor_user_id is not None and payload.user_id != actor_user_id and not _is_organizer(detail, actor_user_id):
        raise DomainError("You can only set your own preferences.", status_code=403)
    return trip_repo.add_constraint(
        trip_id=trip_id,
        user_id=payload.user_id,
        kind=payload.kind,
        value=payload.value,
        is_hard=payload.is_hard,
    )


def delete_constraint(trip_id: int, constraint_id: int, actor_user_id: int) -> dict[str, Any]:
    detail = _require_member(trip_id, actor_user_id)
    owner = None if _is_organizer(detail, actor_user_id) else actor_user_id
    if not trip_repo.delete_constraint(trip_id, constraint_id, owner):
        raise NotFoundError("Preference not found.")
    return {"status": "success"}
