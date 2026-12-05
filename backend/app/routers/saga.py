from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.schemas.saga import SagaRunRequest
from app.services import saga_engine, trip_service

router = APIRouter(prefix="/api/saga", tags=["5.0 Booking Saga (Level 2 DFD)"])


@router.post("/execute")
def run_saga(payload: SagaRunRequest, current_user: dict = Depends(get_current_user)):
    user_id = trip_service.require_itinerary_member(payload.itinerary_id, current_user)
    return saga_engine.execute_booking_saga(
        itinerary_id=payload.itinerary_id,
        payer_user_id=user_id,
        simulate_failure_at=payload.simulate_failure_at,
    )


@router.get("/trip/{trip_id}")
def list_trip_sagas(trip_id: int, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return saga_engine.list_trip_sagas(trip_id)
