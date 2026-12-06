from contextvars import ContextVar
import secrets
from typing import Any

import httpx
import jwt

from app.core.config import settings
from app.core.exceptions import UnauthorizedError
from app.core.security import create_access_token, hash_password, verify_password
from app.repositories import user_repo
from app.schemas.auth import ClerkSyncRequest, LoginRequest, RegisterRequest

_REQUEST_ORIGIN: ContextVar[str] = ContextVar("_REQUEST_ORIGIN", default="")


def register_user(payload: RegisterRequest) -> dict[str, Any]:
    pw_hash = hash_password(payload.password)
    user = user_repo.create_user(
        email=payload.email.lower(),
        full_name=payload.full_name.strip(),
        home_city=payload.home_city.strip(),
        password_hash=pw_hash,
    )
    token = create_access_token(user["user_id"], user["email"], user["full_name"])
    return {"access_token": token, "token_type": "bearer", "user": user}


def login_user(payload: LoginRequest) -> dict[str, Any]:
    user = user_repo.get_user_by_email(payload.email.lower())
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise UnauthorizedError("Invalid email or password")
    token = create_access_token(user["user_id"], user["email"], user["full_name"])
    user.pop("password_hash", None)
    return {"access_token": token, "token_type": "bearer", "user": user}


def _verify_clerk_profile(token: str, clerk_id: str, email: str) -> None:
    if not settings.clerk_secret_key:
        raise UnauthorizedError("Clerk sign-in is unavailable until the server is configured.")

    headers = {"Authorization": f"Bearer {settings.clerk_secret_key}"}
    try:
        key_id = jwt.get_unverified_header(token)["kid"]
        with httpx.Client(base_url="https://api.clerk.com/v1", timeout=6.0, headers=headers) as client:
            jwks = client.get("/jwks").raise_for_status().json()
            key = next(key for key in jwks["keys"] if key["kid"] == key_id)
            claims = jwt.decode(token, jwt.PyJWK.from_dict(key).key, algorithms=["RS256"], options={
                "require": ["sub", "exp", "nbf", "iat"],
            })
            authorized_origins = set(settings.get_allowed_origins())
            invite_base = settings.get_chat_invite_base_url()
            if invite_base:
                authorized_origins.add(invite_base)
            req_origin = _REQUEST_ORIGIN.get("").strip().rstrip("/")
            if req_origin:
                authorized_origins.add(req_origin)
            azp = str(claims.get("azp") or "").rstrip("/")
            if claims.get("sub") != clerk_id or (azp and azp not in authorized_origins):
                raise UnauthorizedError("Invalid Clerk user session.")
            profile = client.get(f"/users/{clerk_id}").raise_for_status().json()
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, StopIteration, TypeError, ValueError) as exc:
        raise UnauthorizedError("Invalid or expired Clerk user session.") from exc

    if not any(
        (address.get("verification") or {}).get("status") == "verified"
        and address.get("email_address", "").lower() == email
        for address in profile.get("email_addresses", [])
    ):
        raise UnauthorizedError("The Clerk account must verify this email address.")


def sync_clerk_user(
    payload: ClerkSyncRequest,
    session_token: str = "",
    request_origin: str = "",
) -> dict[str, Any]:
    email = payload.email.lower().strip()
    tok_ctx = _REQUEST_ORIGIN.set(request_origin)
    try:
        _verify_clerk_profile(session_token, payload.clerk_id or "", email)
    finally:
        _REQUEST_ORIGIN.reset(tok_ctx)

    user = user_repo.get_user_by_email(email)
    if not user:
        pw_hash = hash_password(secrets.token_urlsafe(48))
        user = user_repo.create_user(
            email=email,
            full_name=payload.full_name.strip() or "Traveler",
            home_city=payload.home_city.strip() or "Bengaluru",
            password_hash=pw_hash,
        )
    token = create_access_token(user["user_id"], user["email"], user["full_name"])
    user_data = dict(user)
    user_data.pop("password_hash", None)
    if payload.avatar_url:
        user_data["avatar_url"] = payload.avatar_url
    return {"access_token": token, "token_type": "bearer", "user": user_data}

