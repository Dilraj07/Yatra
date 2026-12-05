from typing import Literal, Optional
from pydantic import BaseModel, Field


class PaymentOrderCreate(BaseModel):
    trip_id: int = Field(gt=0)
    itinerary_id: Optional[int] = Field(default=None, gt=0)
    conversation_id: Optional[int] = Field(default=None, gt=0)
    amount_inr: Optional[float] = Field(default=None, gt=0)
    purpose: Literal["ITINERARY_BOOKING", "PER_MEMBER_SHARE", "EXPENSE_SETTLEMENT"] = "ITINERARY_BOOKING"
    description: str = Field(default="", max_length=300)
    payment_method: str = Field(default="RAZORPAY", max_length=60)
    payee_user_id: Optional[int] = Field(default=None, gt=0)


class PaymentVerifyRequest(BaseModel):
    razorpay_order_id: str = Field(..., min_length=4, max_length=120)
    razorpay_payment_id: str = Field(..., min_length=4, max_length=120)
    razorpay_signature: str = Field(..., min_length=8, max_length=256)
    payment_method: str = Field(default="RAZORPAY", max_length=60)
    execute_booking: bool = True


class PaymentFailRequest(BaseModel):
    razorpay_order_id: str = Field(..., min_length=4, max_length=120)
    reason: str = Field(default="Payment declined", max_length=300)


class PaymentRefundRequest(BaseModel):
    reason: str = Field(default="Requested by traveler", max_length=300)
