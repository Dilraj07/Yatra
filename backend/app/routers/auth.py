from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.security import get_current_user
from app.repositories import user_repo
from app.schemas.auth import ClerkSyncRequest, LoginRequest, RegisterRequest
from app.services import auth_service

router = APIRouter(prefix="/api/auth", tags=["Auth & Users"])


@router.post("/register", status_code=201)
def register(payload: RegisterRequest):
    return auth_service.register_user(payload)


@router.post("/login")
def login(payload: LoginRequest):
    return auth_service.login_user(payload)


@router.post("/clerk-sync")
def clerk_sync(
    payload: ClerkSyncRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer()),
):
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    request_origin = f"{proto}://{host}".rstrip("/") if host else ""
    return auth_service.sync_clerk_user(
        payload,
        credentials.credentials,
        request_origin=request_origin,
    )


@router.get("/users")
def list_users(_user: dict = Depends(get_current_user)):
    return user_repo.list_users()

