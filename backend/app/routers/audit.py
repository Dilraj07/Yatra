from fastapi import APIRouter, Depends, Query

from app.core.security import get_current_user
from app.repositories import audit_repo
from app.services import trip_service

router = APIRouter(prefix="/api/audit", tags=["Audit Log & NoSQL Inspector"])


@router.get("/postgres-log")
def get_audit_log(trip_id: int, limit: int = Query(40, ge=1, le=200), user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return audit_repo.list_audit_log(trip_id, limit)


@router.get("/nosql-documents")
def get_nosql_documents(trip_id: int, limit: int = Query(20, ge=1, le=100), user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return audit_repo.list_nosql_documents(trip_id, limit)


@router.get("/system-status")
def get_system_status(_user: dict = Depends(get_current_user)):
    return audit_repo.get_system_status()
