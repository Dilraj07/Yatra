from fastapi import APIRouter, Depends

from app.core.db import get_pg_conn
from app.core.exceptions import DomainError, NotFoundError
from app.core.security import get_current_user, require_operator
from app.repositories import inventory_repo, itinerary_repo
from app.schemas.inventory import HoldCreate, PoiCreate, SlotCreate
from app.services import inventory_service, trip_service

router = APIRouter(prefix="/api/inventory", tags=["2.0 Site Operator & Capacity Slots"])


@router.get("/suppliers")
def list_suppliers():
    return inventory_repo.list_suppliers()


@router.get("/pois")
def list_pois():
    return inventory_repo.list_pois()


@router.post("/pois", status_code=201)
def create_poi(payload: PoiCreate, _user: dict = Depends(require_operator)):
    return inventory_service.create_poi(payload)


@router.get("/slots")
def list_slots(include_past: bool = False):
    return inventory_repo.list_slots(include_past)


@router.get("/trip/{trip_id}/slots")
def list_trip_slots(trip_id: int, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return inventory_repo.list_trip_slots(trip_id)


@router.post("/slots", status_code=201)
def create_slot(payload: SlotCreate, _user: dict = Depends(require_operator)):
    return inventory_service.create_slot(payload)


@router.get("/holds")
def list_holds(trip_id: int, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return inventory_repo.list_trip_holds(trip_id)


@router.post("/holds", status_code=201)
def create_hold(payload: HoldCreate, user: dict = Depends(get_current_user)):
    if payload.leg_id is None:
        raise DomainError("Add the ticket slot to a trip itinerary before reserving seats.")
    trip_service.require_itinerary_member(None, user, leg_id=payload.leg_id)
    leg = itinerary_repo.get_leg(payload.leg_id)
    if not leg or leg["slot_id"] != payload.slot_id:
        raise DomainError("The ticket slot must match the selected itinerary leg.")
    return inventory_service.create_hold(payload)


@router.post("/holds/{hold_id}/release")
def release_hold(hold_id: int, user: dict = Depends(get_current_user)):
    with get_pg_conn() as conn:
        hold = conn.execute(
            """SELECT sh.state, COALESCE(i.trip_id, (SELECT pa.trip_id FROM chat_plan_action pa
                     WHERE pa.hold_id = sh.hold_id ORDER BY pa.action_id DESC LIMIT 1)) AS trip_id
               FROM slot_hold sh LEFT JOIN itinerary_leg l ON l.leg_id = sh.leg_id
               LEFT JOIN itinerary i ON i.itinerary_id = l.itinerary_id WHERE sh.hold_id = %s""",
            (hold_id,),
        ).fetchone()
    if not hold or hold["trip_id"] is None:
        raise NotFoundError("Reservation not found in your trips.")
    trip_service.require_trip_member(hold["trip_id"], user)
    if hold["state"] != "HELD":
        raise DomainError("Only an active hold can be released from this tab.")
    return inventory_service.release_hold(hold_id)


@router.post("/holds/expire-stale")
def expire_stale_holds(_user: dict = Depends(get_current_user)):
    ids = inventory_repo.expire_stale_holds()
    return {"expired_count": len(ids), "expired_ids": ids}
