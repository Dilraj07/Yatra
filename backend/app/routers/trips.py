from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.repositories import trip_repo
from app.schemas.trip import ConstraintAdd, MemberAdd, MemberUpdate, TripCreate, TripUpdate
from app.services import trip_service

router = APIRouter(prefix="/api/trips", tags=["1.0 Trips & Members"])


def _uid(current_user: dict) -> int:
    return int(current_user.get("user_id") or current_user.get("sub"))


@router.get("")
def list_trips(current_user: dict = Depends(get_current_user)):
    return trip_repo.list_trips(_uid(current_user))


@router.get("/grouped-overview")
def get_grouped_overview(current_user: dict = Depends(get_current_user)):
    return trip_repo.get_grouped_overview(_uid(current_user))


@router.post("", status_code=201)
def create_trip(payload: TripCreate, current_user: dict = Depends(get_current_user)):
    return trip_service.create_trip(_uid(current_user), payload)


@router.get("/{trip_id}")
def get_trip_detail(trip_id: int, current_user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, current_user)
    return trip_service.get_trip(trip_id)


@router.patch("/{trip_id}")
def update_trip(trip_id: int, payload: TripUpdate, current_user: dict = Depends(get_current_user)):
    return trip_service.update_trip(trip_id, payload, _uid(current_user))


@router.post("/{trip_id}/cancel")
def cancel_trip(trip_id: int, current_user: dict = Depends(get_current_user)):
    return trip_service.cancel_trip(trip_id, _uid(current_user))


@router.patch("/{trip_id}/members/me")
def update_my_membership(trip_id: int, payload: MemberUpdate, current_user: dict = Depends(get_current_user)):
    return trip_service.update_my_membership(trip_id, payload, _uid(current_user))


@router.post("/{trip_id}/members", status_code=201)
def add_member(trip_id: int, payload: MemberAdd, current_user: dict = Depends(get_current_user)):
    return trip_service.add_member(trip_id, payload, actor_user_id=_uid(current_user))


@router.delete("/{trip_id}/members/{user_id}")
def remove_member(trip_id: int, user_id: int, current_user: dict = Depends(get_current_user)):
    return trip_service.remove_member(trip_id, user_id, actor_user_id=_uid(current_user))


@router.post("/{trip_id}/constraints", status_code=201)
def add_constraint(trip_id: int, payload: ConstraintAdd, current_user: dict = Depends(get_current_user)):
    return trip_service.add_constraint(trip_id, payload, actor_user_id=_uid(current_user))


@router.delete("/{trip_id}/constraints/{constraint_id}")
def delete_constraint(trip_id: int, constraint_id: int, current_user: dict = Depends(get_current_user)):
    return trip_service.delete_constraint(trip_id, constraint_id, _uid(current_user))
