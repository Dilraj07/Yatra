from typing import Any
from app.core.db import get_pg_conn


def create_user(email: str, full_name: str, home_city: str, password_hash: str) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO app_user (email, full_name, home_city, password_hash) "
                "VALUES (%s, %s, %s, %s) RETURNING user_id, email, full_name, home_city, avatar_url, last_seen_at, is_operator, created_at",
                (email, full_name, home_city, password_hash),
            )
            user = cur.fetchone()
            conn.commit()
            return user


def get_user_by_email(email: str) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, email, full_name, home_city, avatar_url, last_seen_at, is_operator, password_hash FROM app_user WHERE email = %s",
                (email,),
            )
            return cur.fetchone()


def list_chat_users() -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT user_id, full_name, home_city, avatar_url FROM app_user ORDER BY full_name, user_id"
        ).fetchall()


def is_operator(user_id: int) -> bool:
    with get_pg_conn() as conn:
        row = conn.execute("SELECT is_operator FROM app_user WHERE user_id = %s", (user_id,)).fetchone()
        return bool(row and row["is_operator"])


def list_users() -> list[dict[str, Any]]:
    """People who can be added to a trip. Emails stay private."""
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT user_id, full_name, home_city, avatar_url FROM app_user WHERE NOT is_operator ORDER BY user_id"
        ).fetchall()
