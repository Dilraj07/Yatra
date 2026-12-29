from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.schemas.expense import ExpenseCreate
from app.services import expense_service, trip_service

router = APIRouter(prefix="/api/expenses", tags=["6.0 Expenses & Double-Entry Ledger"])


@router.get("/trip/{trip_id}")
def get_trip_finances(trip_id: int, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return expense_service.get_trip_finances(trip_id)


@router.post("", status_code=201)
def record_expense(payload: ExpenseCreate, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(payload.trip_id, user)
    if payload.leg_id is not None:
        trip_service.require_itinerary_member(None, user, leg_id=payload.leg_id, trip_id=payload.trip_id)
    return expense_service.record_expense(payload)


@router.put("/{expense_id}")
def update_expense(expense_id: int, payload: ExpenseCreate, user: dict = Depends(get_current_user)):
    user_id = trip_service.require_trip_member(payload.trip_id, user)
    return expense_service.update_expense(expense_id, payload, user_id)


@router.delete("/{expense_id}")
def delete_expense(expense_id: int, user: dict = Depends(get_current_user)):
    expense_service.delete_expense(expense_id, int(user.get("user_id") or user["sub"]))
    return {"status": "success"}
