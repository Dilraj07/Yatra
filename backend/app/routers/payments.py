import json
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, Header, Request

from app.core.security import get_current_user
from app.schemas.payment import (
    PaymentFailRequest,
    PaymentOrderCreate,
    PaymentRefundRequest,
    PaymentVerifyRequest,
)
from app.services import payment_service, trip_service

router = APIRouter(prefix="/api/payments", tags=["7.0 Payment Gateway & Settlement"])


def _uid(current_user: dict[str, Any]) -> int:
    return int(current_user.get("user_id") or current_user.get("sub"))


@router.get("/trip/{trip_id}")
def get_trip_payments(trip_id: int, current_user: dict[str, Any] = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, current_user)
    return payment_service.get_trip_payment_summary(trip_id)


@router.post("/webhook")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
):
    raw_body = await request.body()
    event_payload = json.loads(raw_body.decode("utf-8") or "{}")
    return payment_service.handle_razorpay_webhook(raw_body, x_razorpay_signature, event_payload)


@router.post("/orders", status_code=201)
def create_payment_order(payload: PaymentOrderCreate, current_user: dict[str, Any] = Depends(get_current_user)):
    return payment_service.create_checkout_order(_uid(current_user), payload)


@router.post("/verify")
def verify_payment(payload: PaymentVerifyRequest, current_user: dict[str, Any] = Depends(get_current_user)):
    return payment_service.verify_and_capture(_uid(current_user), payload)


@router.post("/fail")
def mark_payment_failed(payload: PaymentFailRequest, current_user: dict[str, Any] = Depends(get_current_user)):
    return payment_service.mark_order_failed(_uid(current_user), payload)


@router.post("/{payment_id}/refund")
def refund_payment(
    payment_id: int,
    payload: Optional[PaymentRefundRequest] = Body(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    return payment_service.refund_payment(payment_id, _uid(current_user), payload.reason if payload else "")
