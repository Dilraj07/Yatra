import json
from typing import Any, Optional

from app.core.db import get_pg_conn


def _json_dumps(val: Any) -> str:
    return json.dumps(val or {}, default=str)


def create_payment_order(
    *,
    trip_id: int,
    user_id: int,
    razorpay_order_id: str,
    amount_inr: float,
    purpose: str = "ITINERARY_BOOKING",
    itinerary_id: Optional[int] = None,
    payment_method: str = "RAZORPAY",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO payment (
                    trip_id, user_id, itinerary_id, razorpay_order_id, amount_inr,
                    status, purpose, payment_method, metadata_json
                )
                VALUES (%s, %s, %s, %s, %s, 'CREATED', %s, %s, %s::jsonb)
                RETURNING *
                """,
                (
                    trip_id,
                    user_id,
                    itinerary_id,
                    razorpay_order_id,
                    round(float(amount_inr), 2),
                    purpose,
                    payment_method,
                    _json_dumps(metadata),
                ),
            )
            row = cur.fetchone()
            conn.commit()
            return row


def get_payment(payment_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.*, u.full_name AS payer_name, u.email AS payer_email
                FROM payment p
                LEFT JOIN app_user u ON u.user_id = p.user_id
                WHERE p.payment_id = %s
                """,
                (payment_id,),
            )
            return cur.fetchone()


def get_payment_by_order_id(razorpay_order_id: str) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.*, u.full_name AS payer_name, u.email AS payer_email
                FROM payment p
                LEFT JOIN app_user u ON u.user_id = p.user_id
                WHERE p.razorpay_order_id = %s
                """,
                (razorpay_order_id,),
            )
            return cur.fetchone()


def list_trip_payments(trip_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.*, u.full_name AS payer_name, u.email AS payer_email
                FROM payment p
                LEFT JOIN app_user u ON u.user_id = p.user_id
                WHERE p.trip_id = %s
                ORDER BY p.created_at DESC, p.payment_id DESC
                """,
                (trip_id,),
            )
            return cur.fetchall()


def capture_payment_atomic(
    *,
    payment_id: int,
    razorpay_payment_id: str,
    signature: str,
    payment_method: str,
    saga_id: Optional[int] = None,
) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE payment
                   SET status = 'CAPTURED',
                       razorpay_payment_id = %s,
                       signature = %s,
                       payment_method = %s,
                       saga_id = COALESCE(%s, saga_id),
                       updated_at = NOW()
                 WHERE payment_id = %s
                   AND status IN ('CREATED', 'AUTHORIZED')
                RETURNING payment_id
                """,
                (razorpay_payment_id, signature, payment_method, saga_id, payment_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return None
    return get_payment(payment_id)


def link_payment_saga(payment_id: int, saga_id: int) -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE payment SET saga_id = %s, updated_at = NOW() WHERE payment_id = %s RETURNING payment_id",
                (saga_id, payment_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return None
    return get_payment(payment_id)


def mark_payment_failed(payment_id: int, reason: str = "") -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE payment
                   SET status = 'FAILED',
                       metadata_json = metadata_json || %s::jsonb,
                       updated_at = NOW()
                 WHERE payment_id = %s AND status IN ('CREATED', 'AUTHORIZED')
                RETURNING payment_id
                """,
                (_json_dumps({"failure_reason": reason}), payment_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return None
    return get_payment(payment_id)


def mark_payment_refunded(payment_id: int, refund_id: str, reason: str = "") -> dict[str, Any] | None:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE payment
                   SET status = 'REFUNDED',
                       metadata_json = metadata_json || %s::jsonb,
                       updated_at = NOW()
                 WHERE payment_id = %s AND status = 'CAPTURED'
                RETURNING payment_id
                """,
                (_json_dumps({"refund_id": refund_id, "refund_reason": reason}), payment_id),
            )
            row = cur.fetchone()
            conn.commit()
            if not row:
                return None
    return get_payment(payment_id)
