import hashlib
import hmac
import logging
import uuid
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any

import httpx
import psycopg

from app.core.config import settings
from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.repositories import chat_repo, itinerary_repo, payment_repo, trip_repo
from app.schemas.expense import ExpenseCreate
from app.schemas.payment import PaymentFailRequest, PaymentOrderCreate, PaymentVerifyRequest
from app.services import expense_service, saga_engine
from app.services.realtime_manager import realtime_manager
from app.services.suppliers import refund_payment_razorpay

logger = logging.getLogger("yatra.payment")

SANDBOX_HMAC_KEY = "yatra_rzp_test"


def _hmac_secret() -> bytes:
    return (settings.razorpay_key_secret or SANDBOX_HMAC_KEY).encode("utf-8")


def compute_razorpay_signature(order_id: str, payment_id: str, secret: bytes | None = None) -> str:
    key = secret or _hmac_secret()
    payload = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def verify_razorpay_signature(order_id: str, payment_id: str, signature: str, *, sandbox: bool = False) -> bool:
    expected = compute_razorpay_signature(order_id, payment_id, SANDBOX_HMAC_KEY.encode() if sandbox else None)
    return hmac.compare_digest(expected, (signature or "").strip())


def _confirm_gateway_capture(payment: dict[str, Any], payment_id: str) -> str:
    amount_paise = int(Decimal(str(payment["amount_inr"])) * 100)
    currency = payment["currency"]
    path = f"https://api.razorpay.com/v1/payments/{payment_id}"
    auth = (settings.razorpay_key_id, settings.razorpay_key_secret)
    try:
        with httpx.Client(timeout=8.0, auth=auth) as client:
            detail = client.get(path).raise_for_status().json()
            if (detail.get("order_id"), detail.get("amount"), detail.get("currency")) != (
                payment["razorpay_order_id"], amount_paise, currency
            ):
                raise ConflictError("Razorpay returned a payment that does not match this order.")
            if detail.get("status") == "authorized":
                response = client.post(f"{path}/capture", json={"amount": amount_paise, "currency": currency})
                detail = (response if response.is_success else client.get(path)).raise_for_status().json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DomainError("Razorpay capture could not be confirmed. Check the payment before retrying checkout.", status_code=502) from exc
    if detail.get("status") != "captured":
        raise ConflictError("Razorpay has not captured this payment yet.")
    return str(detail.get("method") or "RAZORPAY")


def verify_razorpay_webhook_signature(raw_body: bytes, signature: str) -> bool:
    configured = settings.razorpay_webhook_secret or settings.razorpay_key_secret
    if not configured and not settings.allow_sandbox_fallback:
        return False
    secret = (configured or SANDBOX_HMAC_KEY).encode("utf-8")
    expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())


def _require_trip_member(trip_id: int, user_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not trip_repo.is_trip_member(trip_id, user_id):
        raise DomainError("Only trip members can initiate or verify payments for this trip.")
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail or not detail.get("trip"):
        raise NotFoundError(f"Trip {trip_id} not found")
    members = detail.get("members") or []
    if not any(int(m["user_id"]) == int(user_id) for m in members):
        raise DomainError("Only trip members can initiate or verify payments for this trip.")
    return detail["trip"], members


def _broadcast_trip_chat_payment(
    *,
    trip_id: int,
    actor_user_id: int,
    title: str,
    lines: list[str],
    payment: dict[str, Any],
    saga_res: dict[str, Any] | None = None,
) -> None:
    try:
        conversation_id = (payment.get("metadata_json") or {}).get("conversation_id")
        conv = chat_repo.get_conversation(conversation_id) if conversation_id else None
        if not conv or conv.get("trip_id") != trip_id:
            conv = chat_repo.get_trip_conversation(trip_id)
        if not conv:
            return
        conv_id = int(conv["conversation_id"])
        member_ids = chat_repo.get_member_user_ids(conv_id)
        body = "\n".join([f"**{title}**", *[f"- {ln}" for ln in lines]])
        msg = chat_repo.create_message(
            conversation_id=conv_id,
            sender_id=None,
            sender_name="Yatra Copilot",
            sender_type="AGENT",
            message_type="PLAN_SUMMARY",
            body=body,
            agent_metadata={
                "classification": "PAYMENT_CONFIRMED",
                "trip_id": trip_id,
                "payment_id": payment["payment_id"],
                "saga_id": saga_res["saga"]["saga_id"] if saga_res and saga_res.get("saga") else None,
            },
            viewer_user_id=actor_user_id,
        )
        realtime_manager.broadcast_to_users_sync(
            member_ids, "message_new", {"conversation_id": conv_id, "message": msg}
        )
        realtime_manager.broadcast_to_users_sync(
            member_ids, "payment_updated", {"conversation_id": conv_id, "trip_id": trip_id, "payment": payment}
        )
        if saga_res:
            realtime_manager.broadcast_to_users_sync(
                member_ids, "itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id}
            )
    except Exception as exc:
        logger.warning("Payment chat notification skipped: %s", exc)


def booking_shares(
    total_inr: float, member_ids: list[int], payments: list[dict[str, Any]], itinerary_id: int
) -> dict[str, Any]:
    """Who still owes what towards a plan. An equal split, with odd paise on the first member."""
    total = Decimal(str(total_inr)).quantize(Decimal("0.01"))
    base = (total / max(1, len(member_ids))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    share = {uid: base for uid in member_ids}
    if member_ids:
        share[member_ids[0]] += total - base * len(member_ids)

    booking_payments = [
        p for p in payments
        if p["status"] == "CAPTURED" and p.get("itinerary_id") == itinerary_id
        and p["purpose"] in saga_engine.BOOKING_PURPOSES
    ]
    own_paid: dict[int, Decimal] = {uid: Decimal(0) for uid in member_ids}
    covered_by_group_payment = False
    for p in booking_payments:
        if p["purpose"] == "PER_MEMBER_SHARE":
            own_paid[int(p["user_id"])] = own_paid.get(int(p["user_id"]), Decimal(0)) + Decimal(str(p["amount_inr"]))
        else:
            covered_by_group_payment = True
    paid = sum((Decimal(str(p["amount_inr"])) for p in booking_payments), Decimal(0))
    remaining = max(Decimal(0), total - paid)
    due = {
        uid: Decimal(0) if covered_by_group_payment else min(remaining, max(Decimal(0), share[uid] - own_paid[uid]))
        for uid in member_ids
    }
    return {"total": total, "paid": paid, "remaining": remaining, "share": share, "due": due}


def _settlement_amount(actor_user_id: int, payload: PaymentOrderCreate, members: list[dict[str, Any]]) -> Decimal:
    if not payload.payee_user_id:
        raise DomainError("payee_user_id is required for expense settlement payments.")
    if not any(int(m["user_id"]) == int(payload.payee_user_id) for m in members):
        raise DomainError("Payee must be a member of the trip.")
    # The signed-in user is recorded as the payer, so they must be the one who owes.
    net = {
        int(b["user_id"]): Decimal(str(b["net_balance_inr"]))
        for b in expense_service.get_trip_finances(payload.trip_id)["balances"]
    }
    limit = min(-net.get(int(actor_user_id), Decimal(0)), net.get(int(payload.payee_user_id), Decimal(0)))
    if limit <= 0:
        raise DomainError("Only the person who owes can settle, by paying someone who is owed.")
    amount = Decimal(str(payload.amount_inr)) if payload.amount_inr is not None else limit
    if amount > limit:
        raise DomainError(f"You only owe INR {limit:,.2f} here.")
    return amount


def _booking_amount(actor_user_id: int, payload: PaymentOrderCreate, members: list[dict[str, Any]]) -> Decimal:
    if not payload.itinerary_id:
        raise DomainError("Choose the plan this payment is for.")
    itin = itinerary_repo.get_itinerary(payload.itinerary_id)
    if not itin or int(itin["trip_id"]) != int(payload.trip_id):
        raise NotFoundError(f"Itinerary {payload.itinerary_id} not found for trip {payload.trip_id}")
    if itin["status"] == "CONFIRMED":
        raise ConflictError("This plan is already booked and paid for.")
    if itin["status"] != "APPROVED":
        raise ConflictError("The group must approve this plan before anyone pays for it.")
    legs = itin.get("legs") or []
    saga_engine.check_booking_capacity(legs, len(members))
    split = booking_shares(
        sum(float(l.get("est_cost_inr") or 0) for l in legs),
        [int(m["user_id"]) for m in members],
        payment_repo.list_trip_payments(payload.trip_id),
        int(itin["itinerary_id"]),
    )
    if split["remaining"] <= 0:
        raise ConflictError("This plan is already fully paid.")
    if payload.purpose == "ITINERARY_BOOKING":
        return split["remaining"]
    due = split["due"].get(int(actor_user_id), Decimal(0))
    if due <= 0:
        raise ConflictError("You have already paid your share.")
    return due


def create_checkout_order(actor_user_id: int, payload: PaymentOrderCreate) -> dict[str, Any]:
    trip, members = _require_trip_member(payload.trip_id, actor_user_id)
    if payload.conversation_id:
        conversation = chat_repo.get_conversation(payload.conversation_id)
        if not conversation or conversation.get("trip_id") != payload.trip_id or not chat_repo.get_member(payload.conversation_id, actor_user_id):
            raise DomainError("Checkout must start in a conversation you belong to for this trip.")

    if payload.purpose == "EXPENSE_SETTLEMENT":
        amount_inr = _settlement_amount(actor_user_id, payload, members)
    else:
        # The amount always comes from the plan, never from the browser.
        amount_inr = _booking_amount(actor_user_id, payload, members)

    amount_inr = float(Decimal(str(amount_inr)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    amount_paise = int(round(amount_inr * 100))

    order_id = f"order_{uuid.uuid4().hex[:14]}"
    sandbox_mode = True
    if settings.razorpay_key_id or settings.razorpay_key_secret:
        if not (settings.razorpay_key_id and settings.razorpay_key_secret):
            raise DomainError("Both Razorpay API credentials are required for hosted checkout.", status_code=503)
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post(
                    "https://api.razorpay.com/v1/orders",
                    auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
                    json={
                        "amount": amount_paise,
                        "currency": "INR",
                        "receipt": f"trip_{payload.trip_id}_{uuid.uuid4().hex[:8]}",
                    },
                )
                order_id = r.raise_for_status().json()["id"]
                sandbox_mode = False
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise DomainError("Razorpay could not create the checkout order. Verify the API credentials and try again.", status_code=502) from exc

    if sandbox_mode and not settings.allow_sandbox_fallback:
        raise DomainError("Razorpay live credentials are required when sandbox fallback is disabled.")

    meta = {
        "description": payload.description or trip.get("title", "Yatra Trip Payment"),
        "payee_user_id": payload.payee_user_id,
        "conversation_id": payload.conversation_id,
        "sandbox_mode": sandbox_mode,
        "gateway_mode": "local" if sandbox_mode else "test" if settings.razorpay_key_id.startswith("rzp_test_") else "live",
    }
    payment = payment_repo.create_payment_order(
        trip_id=payload.trip_id,
        user_id=actor_user_id,
        razorpay_order_id=order_id,
        amount_inr=amount_inr,
        purpose=payload.purpose,
        itinerary_id=payload.itinerary_id,
        payment_method=payload.payment_method,
        metadata=meta,
    )
    return {
        "payment": payment,
        "order_id": order_id,
        "amount_inr": amount_inr,
        "amount_paise": amount_paise,
        "currency": "INR",
        "key_id": settings.razorpay_key_id or "rzp_test_yatra_sandbox",
        "sandbox_mode": sandbox_mode,
        "gateway_mode": meta["gateway_mode"],
        "sandbox_hmac_key": SANDBOX_HMAC_KEY if sandbox_mode else None,
    }


def _book_paid_plan(itinerary_id: int, payer_user_id: int) -> dict[str, Any] | None:
    """Book a fully paid plan. The money is already captured, so a refusal is reported, never raised.

    Returns None when another member's payment, captured at the same moment, is already booking it.
    """
    try:
        return saga_engine.execute_booking_saga(itinerary_id=itinerary_id, payer_user_id=payer_user_id)
    except DomainError as exc:
        if saga_engine.has_active_booking(itinerary_id):
            return None
        return {"saga": None, "rolled_back": True, "failure_reason": exc.message}
    except psycopg.Error:
        logger.exception("Booking failed for itinerary %s", itinerary_id)
        return {"saga": None, "rolled_back": True, "failure_reason": "The booking could not be saved."}


def _announce_booking_payment(
    payment: dict[str, Any],
    actor_user_id: int,
    purpose: str,
    split: dict[str, Any],
    saga_res: dict[str, Any] | None,
    meta: dict[str, Any],
) -> None:
    paid = f"INR {float(payment['amount_inr']):,.2f}"
    if saga_res and saga_res["rolled_back"]:
        refunded = payment["status"] == "REFUNDED"
        title = "Booking Rolled Back & Refunded" if refunded else "Booking Rolled Back"
        kept = "refunded" if refunded else "kept as credit for another try" if purpose == "PER_MEMBER_SHARE" else "still captured, refund not confirmed"
        lines = [f"Amount: {paid} {kept}", f"Reason: {saga_res['failure_reason']}"]
    elif saga_res:
        title = "Payment & Booking Confirmed"
        lines = [
            f"Paid: {paid} via {payment.get('payment_method') or 'Razorpay'}",
            f"Ref: {payment.get('razorpay_payment_id')} | Booking #{saga_res['saga']['saga_id']}",
            f"Payment mode: {meta.get('gateway_mode', 'local')} · Flight and hotel reservations simulated",
        ]
    else:
        title = "Share Paid" if purpose == "PER_MEMBER_SHARE" else "Payment Received"
        lines = [
            f"{payment.get('payer_name') or 'A member'} paid {paid}",
            f"Still to pay before booking: INR {float(split['remaining']):,.2f}",
        ]
    _broadcast_trip_chat_payment(
        trip_id=int(payment["trip_id"]), actor_user_id=actor_user_id, title=title, lines=lines,
        payment=payment, saga_res=saga_res if saga_res and saga_res["saga"] else None,
    )


def _finalize_captured_payment(
    captured: dict[str, Any],
    actor_user_id: int,
    execute_booking: bool = True,
) -> dict[str, Any]:
    saga_res = None
    expense_res = None
    trip_id = int(captured["trip_id"])
    purpose = captured.get("purpose") or "ITINERARY_BOOKING"
    meta = captured.get("metadata_json") or {}

    if purpose in saga_engine.BOOKING_PURPOSES and captured.get("itinerary_id"):
        itinerary_id = int(captured["itinerary_id"])
        detail = trip_repo.get_trip_detail(trip_id) or {}
        itin = itinerary_repo.get_itinerary(itinerary_id) or {}
        member_ids = [int(m["user_id"]) for m in detail.get("members") or []]
        total = sum(float(l.get("est_cost_inr") or 0) for l in itin.get("legs") or [])
        payments = payment_repo.list_trip_payments(trip_id)
        # What each member owed just before this payment, so nobody is charged for a share they already paid.
        before = booking_shares(
            total, member_ids, [p for p in payments if p["payment_id"] != captured["payment_id"]], itinerary_id
        )
        after = booking_shares(total, member_ids, payments, itinerary_id)
        if purpose == "ITINERARY_BOOKING" and (itin.get("status") != "APPROVED" or before["remaining"] <= 0):
            # Someone else booked first, or the plan changed while this checkout was open.
            captured = _refund_one(captured, "The plan was already paid for or changed during checkout.")
            saga_res = {"saga": None, "rolled_back": True, "failure_reason": "This plan was already booked or changed while you were paying."}
        else:
            expense_res = expense_service.record_payment_expense(captured, purpose, before["due"])
            if after["remaining"] <= 0 and execute_booking:
                saga_res = _book_paid_plan(itinerary_id, int(captured["user_id"]))
                if purpose == "ITINERARY_BOOKING" and saga_res and saga_res["rolled_back"]:
                    try:
                        captured = _refund_one(captured, f"Booking rollback: {saga_res['failure_reason']}")
                    except DomainError as exc:
                        saga_res["refund_error"] = exc.message
        captured = payment_repo.get_payment(int(captured["payment_id"])) or captured
        _announce_booking_payment(captured, actor_user_id, purpose, after, saga_res, meta)
    elif purpose == "EXPENSE_SETTLEMENT" and meta.get("payee_user_id"):
        payee_id = int(meta["payee_user_id"])
        expense_res = expense_service.record_expense(
            ExpenseCreate(
                trip_id=trip_id,
                payer_id=int(captured["user_id"]),
                description=f"Settlement payment ({captured['razorpay_payment_id']})",  # matched on refund
                amount=float(captured["amount_inr"]),
                currency="INR",
                fx_to_inr=1.0,
                rule="EXACT",
                exact_shares={payee_id: float(captured["amount_inr"])},
            )
        )
        _broadcast_trip_chat_payment(
            trip_id=trip_id,
            actor_user_id=actor_user_id,
            title="Split Settlement Captured",
            lines=[
                f"Paid: INR {float(captured['amount_inr']):,.2f} via {captured.get('payment_method', 'Razorpay')}",
                f"Ref: {captured.get('razorpay_payment_id')}",
            ],
            payment=captured,
        )

    return {
        "payment": captured,
        "saga": saga_res,
        "expense": expense_res,
    }


def verify_and_capture(actor_user_id: int, payload: PaymentVerifyRequest) -> dict[str, Any]:
    payment = payment_repo.get_payment_by_order_id(payload.razorpay_order_id)
    if not payment:
        raise NotFoundError(f"Payment order {payload.razorpay_order_id} not found")

    trip, _ = _require_trip_member(int(payment["trip_id"]), actor_user_id)
    is_owner = int(payment["user_id"]) == int(actor_user_id)
    is_organizer = int(trip.get("organizer_id") or 0) == int(actor_user_id)
    if not (is_owner or is_organizer):
        raise DomainError("Only the order creator or trip organizer can verify this payment.")

    if payment["status"] == "CAPTURED":
        raise ConflictError("Payment order has already been captured.")
    if payment["status"] == "REFUNDED":
        raise ConflictError(f"Cannot capture payment in '{payment['status']}' state.")

    sandbox = bool((payment.get("metadata_json") or {}).get("sandbox_mode"))
    if not verify_razorpay_signature(
        payload.razorpay_order_id,
        payload.razorpay_payment_id,
        payload.razorpay_signature,
        sandbox=sandbox,
    ):
        payment_repo.mark_payment_failed(int(payment["payment_id"]), "Invalid HMAC-SHA256 signature")
        raise DomainError("Invalid Razorpay HMAC-SHA256 signature.")

    method = payload.payment_method if sandbox else _confirm_gateway_capture(payment, payload.razorpay_payment_id)
    captured = payment_repo.capture_payment_atomic(
        payment_id=int(payment["payment_id"]),
        razorpay_payment_id=payload.razorpay_payment_id,
        signature=payload.razorpay_signature,
        payment_method=method,
    )
    if not captured:
        raise ConflictError("Payment was concurrently captured or modified.")

    return _finalize_captured_payment(
        captured,
        actor_user_id=actor_user_id,
        execute_booking=payload.execute_booking,
    )


def handle_razorpay_webhook(raw_body: bytes, signature: str, event_payload: dict[str, Any]) -> dict[str, Any]:
    if not verify_razorpay_webhook_signature(raw_body, signature):
        raise DomainError("Invalid Razorpay webhook signature.")

    event = str(event_payload.get("event") or "")
    entity = (event_payload.get("payload") or {}).get("payment", {}).get("entity") or {}
    order_id = str(entity.get("order_id") or "")
    rzp_payment_id = str(entity.get("id") or "")

    if not order_id:
        return {"status": "ignored", "event": event}

    payment = payment_repo.get_payment_by_order_id(order_id)
    if not payment:
        return {"status": "ignored", "reason": "order_not_found", "order_id": order_id}

    if event in ("payment.captured", "order.paid"):
        if payment["status"] == "CAPTURED":
            return {"status": "already_captured", "payment_id": payment["payment_id"]}
        if payment["status"] == "REFUNDED":
            return {"status": "ignored", "reason": f"status_{payment['status']}"}
        captured = payment_repo.capture_payment_atomic(
            payment_id=int(payment["payment_id"]),
            razorpay_payment_id=rzp_payment_id or f"pay_wh_{uuid.uuid4().hex[:10]}",
            signature=signature,
            payment_method=str(entity.get("method") or "Razorpay Webhook"),
        )
        if not captured:
            return {"status": "already_captured", "payment_id": payment["payment_id"]}
        res = _finalize_captured_payment(captured, actor_user_id=int(captured["user_id"]), execute_booking=True)
        return {"status": "captured", **res}

    if event == "payment.failed":
        if payment["status"] in ("CREATED", "AUTHORIZED"):
            reason = str(entity.get("error_description") or "Webhook reported payment failure")
            payment_repo.mark_payment_failed(int(payment["payment_id"]), reason)
        return {"status": "marked_failed", "order_id": order_id}

    return {"status": "ignored", "event": event}


def mark_order_failed(actor_user_id: int, payload: PaymentFailRequest) -> dict[str, Any]:
    payment = payment_repo.get_payment_by_order_id(payload.razorpay_order_id)
    if not payment:
        raise NotFoundError("Payment order not found")
    _require_trip_member(int(payment["trip_id"]), actor_user_id)
    if int(payment["user_id"]) != int(actor_user_id):
        raise DomainError("Only the person paying can cancel this checkout.", status_code=403)
    updated = payment_repo.mark_payment_failed(int(payment["payment_id"]), payload.reason)
    return {"payment": updated or payment}


def refund_payment(payment_id: int, actor_user_id: int, reason: str = "") -> dict[str, Any]:
    payment = payment_repo.get_payment(payment_id)
    if not payment:
        raise NotFoundError(f"Payment {payment_id} not found")
    trip, _ = _require_trip_member(int(payment["trip_id"]), actor_user_id)
    is_payer = int(payment["user_id"]) == int(actor_user_id)
    is_organizer = int(trip.get("organizer_id") or 0) == int(actor_user_id)
    if not (is_payer or is_organizer):
        raise DomainError("Only the payer or trip organizer can refund this payment.")
    if payment["status"] != "CAPTURED":
        raise ConflictError(f"Only CAPTURED payments can be refunded (current: {payment['status']}).")

    itin = itinerary_repo.get_itinerary(int(payment["itinerary_id"])) if payment.get("itinerary_id") else None
    funds_booking = bool(
        itin and itin["status"] == "CONFIRMED" and payment.get("purpose") in saga_engine.BOOKING_PURPOSES
    )
    others = []
    if funds_booking:
        others = [
            p for p in payment_repo.list_trip_payments(int(payment["trip_id"]))
            if p["status"] == "CAPTURED" and p["payment_id"] != payment["payment_id"]
            and p.get("itinerary_id") == payment["itinerary_id"] and p["purpose"] in saga_engine.BOOKING_PURPOSES
        ]
        if others and not is_organizer:
            raise DomainError("This payment is part of the group's booking. Ask the organizer to cancel the booking.")

    refunded = _refund_one(payment, reason)
    result: dict[str, Any] = {
        "payment": refunded, "refund": {"refund_id": (refunded.get("metadata_json") or {}).get("refund_id")},
        "booking_cancelled": False, "also_refunded": 0, "refund_errors": [],
    }
    if funds_booking:
        saga_engine.cancel_confirmed_booking(int(payment["itinerary_id"]), reason or "Payment refunded")
        result["booking_cancelled"] = True
        for other in others:
            try:
                _refund_one(other, reason or "Booking cancelled")
                result["also_refunded"] += 1
            except DomainError as exc:
                result["refund_errors"].append(f"Payment #{other['payment_id']}: {exc.message}")
        _broadcast_trip_chat_payment(
            trip_id=int(payment["trip_id"]), actor_user_id=actor_user_id, title="Booking Cancelled & Refunded",
            lines=[f"Refunded {1 + result['also_refunded']} payment(s). The plan is back to approved."],
            payment=refunded,
        )
    return result


def _refund_one(payment: dict[str, Any], reason: str) -> dict[str, Any]:
    require_gateway = (payment.get("metadata_json") or {}).get("sandbox_mode") is False
    try:
        rf = refund_payment_razorpay(
            trip_id=int(payment["trip_id"]),
            saga_id=int(payment["saga_id"]) if payment.get("saga_id") else 0,
            payment_id=payment.get("razorpay_payment_id") or payment["razorpay_order_id"],
            amount_inr=float(payment["amount_inr"]),
            require_gateway=require_gateway,
        )
    except RuntimeError as exc:
        raise DomainError("Razorpay did not confirm the refund. Check the payment in Razorpay before retrying.", status_code=502) from exc
    if require_gateway and rf.get("status") != "processed":
        raise ConflictError("Razorpay has not processed the refund. Check the payment before retrying.")
    updated = payment_repo.mark_payment_refunded(int(payment["payment_id"]), rf["refund_id"], reason)
    if not updated:
        raise ConflictError("Payment could not be refunded.")
    expense_service.remove_payment_expense(payment)
    return updated


def get_trip_payment_summary(trip_id: int) -> dict[str, Any]:
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail or not detail.get("trip"):
        raise NotFoundError(f"Trip {trip_id} not found")
    members = detail.get("members") or []
    member_count = max(1, len(members))

    payments = payment_repo.list_trip_payments(trip_id)
    total_captured = round(sum(float(p["amount_inr"]) for p in payments if p["status"] == "CAPTURED"), 2)
    total_refunded = round(sum(float(p["amount_inr"]) for p in payments if p["status"] == "REFUNDED"), 2)

    active_itin = itinerary_repo.pick_active_itinerary(itinerary_repo.list_trip_itineraries(trip_id))
    itinerary_total = round(sum(float(l.get("est_cost_inr") or 0) for l in active_itin["legs"]), 2) if active_itin else 0.0
    split = booking_shares(
        itinerary_total, [int(m["user_id"]) for m in members], payments,
        int(active_itin["itinerary_id"]) if active_itin else 0,
    )
    paid_by_user: dict[int, float] = {}
    for p in payments:
        if (
            active_itin and p["status"] == "CAPTURED" and p.get("itinerary_id") == active_itin["itinerary_id"]
            and p["purpose"] in saga_engine.BOOKING_PURPOSES
        ):
            uid = int(p["user_id"])
            paid_by_user[uid] = round(paid_by_user.get(uid, 0.0) + float(p["amount_inr"]), 2)

    return {
        "trip_id": trip_id,
        "payments": payments,
        "total_captured_inr": total_captured,
        "total_refunded_inr": total_refunded,
        "itinerary_id": active_itin["itinerary_id"] if active_itin else None,
        "itinerary_status": active_itin["status"] if active_itin else "NONE",
        "itinerary_total_inr": itinerary_total,
        "per_member_share_inr": round(itinerary_total / member_count, 2),
        "paid_towards_plan_inr": float(split["paid"]),
        "outstanding_inr": float(split["remaining"]),
        "member_breakdown": [
            {
                "user_id": int(m["user_id"]),
                "full_name": m["full_name"],
                "share_inr": float(split["share"][int(m["user_id"])]),
                "paid_inr": paid_by_user.get(int(m["user_id"]), 0.0),
                "due_inr": float(split["due"][int(m["user_id"])]),
            }
            for m in members
        ],
    }
