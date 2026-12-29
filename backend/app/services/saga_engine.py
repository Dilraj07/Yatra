import logging
from typing import Any

from app.core.db import get_pg_conn
from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.services.suppliers import (
    book_flight_duffel,
    book_hotel_liteapi,
    cancel_flight_duffel,
    cancel_hotel_liteapi,
    charge_payment_razorpay,
)

logger = logging.getLogger("yatra.saga")

# What members pay towards a trip's booking, as opposed to settling expenses between themselves.
BOOKING_PURPOSES = ("ITINERARY_BOOKING", "PER_MEMBER_SHARE")


def list_trip_sagas(trip_id: int) -> list[dict[str, Any]]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT bs.*, i.version AS itinerary_version, i.summary "
                "FROM booking_saga bs "
                "JOIN itinerary i ON i.itinerary_id = bs.itinerary_id "
                "WHERE i.trip_id = %s ORDER BY bs.saga_id DESC",
                (trip_id,),
            )
            sagas = cur.fetchall()
            for s in sagas:
                cur.execute("SELECT st.*, l.title AS leg_title FROM saga_step st LEFT JOIN itinerary_leg l USING (leg_id) WHERE st.saga_id = %s ORDER BY st.seq", (s["saga_id"],))
                s["steps"] = cur.fetchall()
                cur.execute("SELECT * FROM payment WHERE saga_id = %s ORDER BY payment_id DESC", (s["saga_id"],))
                s["payments"] = cur.fetchall()
            return sagas


def check_booking_capacity(legs: list[dict[str, Any]], member_count: int) -> None:
    seats_needed: dict[int, int] = {}
    with get_pg_conn() as conn:
        for leg in legs:
            slot_id = leg.get("slot_id")
            if slot_id is None:
                continue
            slot = conn.execute(
                """
                SELECT capacity_total - seats_taken AS available,
                       EXISTS (SELECT 1 FROM slot_hold WHERE leg_id = %s AND slot_id = %s AND state = 'HELD' AND held_until > NOW()) AS held,
                       lower(entry_window) <= NOW() AS started
                FROM capacity_slot WHERE slot_id = %s
                """,
                (leg["leg_id"], slot_id, slot_id),
            ).fetchone()
            if not slot:
                raise ConflictError("A timed-entry slot on this plan is no longer available.")
            if slot["started"]:
                raise ConflictError(f"The ticket slot for '{leg['title']}' has already started. Pick a later one.")
            if not slot["held"]:
                seats_needed[slot_id] = seats_needed.get(slot_id, 0) + int((leg.get("supplier_meta") or {}).get("seats", member_count))
                if seats_needed[slot_id] > slot["available"]:
                    raise ConflictError("A timed-entry slot on this plan has too few seats. Update the slot before paying.")


def execute_booking_saga(
    itinerary_id: int,
    payer_user_id: int,
    simulate_failure_at: str | None = None,
) -> dict[str, Any]:
    """Book an approved, fully paid plan. A simulated failure always rolls back, so it needs no payment."""
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT i.itinerary_id, i.status, i.trip_id FROM itinerary i WHERE i.itinerary_id = %s FOR UPDATE",
                (itinerary_id,),
            )
            itin = cur.fetchone()
            if not itin:
                raise NotFoundError(f"Itinerary {itinerary_id} not found")
            if itin["status"] == "CONFIRMED":
                raise ConflictError("This plan is already booked.")
            if itin["status"] != "APPROVED":
                raise ConflictError("The group must approve this plan before it can be booked.")

            trip_id = itin["trip_id"]
            cur.execute("SELECT * FROM itinerary_leg WHERE itinerary_id = %s ORDER BY seq ASC", (itinerary_id,))
            legs = cur.fetchall()
            if not legs:
                raise DomainError("Itinerary has no legs to book")
            if simulate_failure_at in ("FLIGHT", "HOTEL") and not any(l["kind"] == simulate_failure_at for l in legs):
                raise DomainError(f"This plan has no {simulate_failure_at.lower()} to fail on. Try another failure point.")

            cur.execute("SELECT COUNT(*) AS cnt FROM trip_member WHERE trip_id = %s", (trip_id,))
            member_count = cur.fetchone()["cnt"]

            if simulate_failure_at is None:
                cur.execute(
                    "SELECT COALESCE(SUM(amount_inr), 0) AS paid FROM payment "
                    "WHERE itinerary_id = %s AND status = 'CAPTURED' AND purpose = ANY(%s)",
                    (itinerary_id, list(BOOKING_PURPOSES)),
                )
                missing = sum(l["est_cost_inr"] for l in legs) - cur.fetchone()["paid"]
                if missing > 0:
                    raise ConflictError(f"INR {missing:,.2f} is still unpaid. The plan is booked once it is fully paid.")

            cur.execute(
                "SELECT saga_id FROM booking_saga WHERE itinerary_id = %s AND state NOT IN ('ROLLED_BACK', 'FAILED')",
                (itinerary_id,),
            )
            if cur.fetchone():
                raise ConflictError("A booking for this plan is already in progress.")
            cur.execute(
                "INSERT INTO booking_saga (itinerary_id, state) VALUES (%s, 'INITIATED') RETURNING saga_id",
                (itinerary_id,),
            )
            saga_id = cur.fetchone()["saga_id"]
            conn.commit()

    return _run_postgres_saga(saga_id, trip_id, itinerary_id, legs, member_count, simulate_failure_at)


def _run_postgres_saga(
    saga_id: int,
    trip_id: int,
    itinerary_id: int,
    legs: list[dict[str, Any]],
    member_count: int,
    simulate_failure_at: str | None,
) -> dict[str, Any]:
    completed_holds: list[int] = []
    completed_steps: list[dict[str, Any]] = []
    step_seq = 1
    total_cost_inr = sum(float(l["est_cost_inr"]) for l in legs)

    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE booking_saga SET state = 'HOLDING_SLOTS' WHERE saga_id = %s", (saga_id,))
                for leg in legs:
                    if leg["slot_id"] is not None:
                        idem_key = f"saga:{saga_id}:hold:leg:{leg['leg_id']}"
                        cur.execute(
                            "INSERT INTO saga_step (saga_id, leg_id, seq, step_type, state, attempts, idempotency_key) "
                            "VALUES (%s, %s, %s, 'HOLD_SLOT', 'PENDING', 1, %s) RETURNING *",
                            (saga_id, leg["leg_id"], step_seq, idem_key),
                        )
                        step = cur.fetchone()
                        step_seq += 1

                        # Reuse an existing HELD hold if Goal 1 already reserved seats for this leg
                        cur.execute(
                            "SELECT hold_id FROM slot_hold WHERE leg_id = %s AND state = 'HELD' AND held_until > NOW() ORDER BY hold_id DESC LIMIT 1",
                            (leg["leg_id"],),
                        )
                        existing_hold = cur.fetchone()
                        if existing_hold:
                            hold_id = existing_hold["hold_id"]
                            # Keep it from expiring while the booking runs.
                            cur.execute(
                                "UPDATE slot_hold SET held_until = NOW() + INTERVAL '15 minutes' WHERE hold_id = %s", (hold_id,)
                            )
                        else:
                            seats_needed = int((leg.get("supplier_meta") or {}).get("seats", member_count))
                            cur.execute(
                                "INSERT INTO slot_hold (slot_id, leg_id, seats, state) "
                                "VALUES (%s, %s, %s, 'HELD') RETURNING hold_id",
                                (leg["slot_id"], leg["leg_id"], seats_needed),
                            )
                            hold_id = cur.fetchone()["hold_id"]
                        completed_holds.append(hold_id)

                        cur.execute(
                            "UPDATE saga_step SET state = 'COMPLETED', supplier_ref = %s, updated_at = NOW() "
                            "WHERE step_id = %s",
                            (f"hold:{hold_id}", step["step_id"]),
                        )
                        completed_steps.append(
                            {"step_id": step["step_id"], "step_type": "HOLD_SLOT", "supplier_ref": f"hold:{hold_id}", "hold_id": hold_id}
                        )
                conn.commit()

        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE booking_saga SET state = 'BOOKING_SUPPLIERS' WHERE saga_id = %s", (saga_id,))
                conn.commit()

        for leg in legs:
            if leg["kind"] not in ("FLIGHT", "HOTEL"):
                continue
            step_type = "BOOK_FLIGHT" if leg["kind"] == "FLIGHT" else "BOOK_HOTEL"
            idem_key = f"saga:{saga_id}:{step_type.lower()}:leg:{leg['leg_id']}"

            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO saga_step (saga_id, leg_id, seq, step_type, state, attempts, idempotency_key) "
                        "VALUES (%s, %s, %s, %s, 'PENDING', 1, %s) RETURNING *",
                        (saga_id, leg["leg_id"], step_seq, step_type, idem_key),
                    )
                    step = cur.fetchone()
                    step_seq += 1
                    conn.commit()

            try:
                if step_type == "BOOK_FLIGHT":
                    ref = book_flight_duffel(trip_id, saga_id, idem_key, leg, simulate_failure=(simulate_failure_at == "FLIGHT"))["order_ref"]
                else:
                    ref = book_hotel_liteapi(trip_id, saga_id, idem_key, leg, simulate_failure=(simulate_failure_at == "HOTEL"))["booking_ref"]

                with get_pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE saga_step SET state = 'COMPLETED', supplier_ref = %s, updated_at = NOW() WHERE step_id = %s",
                            (ref, step["step_id"]),
                        )
                        conn.commit()
                completed_steps.append({"step_id": step["step_id"], "step_type": step_type, "supplier_ref": ref})
            except Exception as step_exc:
                with get_pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE saga_step SET state = 'FAILED', error_message = %s, updated_at = NOW() WHERE step_id = %s",
                            (str(step_exc), step["step_id"]),
                        )
                        conn.commit()
                raise

        pay_idem = f"saga:{saga_id}:payment:trip:{trip_id}"
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE booking_saga SET state = 'AWAITING_PAYMENT' WHERE saga_id = %s", (saga_id,))
                cur.execute("UPDATE trip SET status = 'PENDING_PAYMENT' WHERE trip_id = %s", (trip_id,))
                cur.execute(
                    "INSERT INTO saga_step (saga_id, leg_id, seq, step_type, state, attempts, idempotency_key) "
                    "VALUES (%s, NULL, %s, 'COLLECT_PAYMENT', 'PENDING', 1, %s) RETURNING *",
                    (saga_id, step_seq, pay_idem),
                )
                pay_step = cur.fetchone()
                conn.commit()

        try:
            if simulate_failure_at is not None:
                charge_payment_razorpay(trip_id, saga_id, pay_idem, total_cost_inr, simulate_failure=True)
            # The money was captured before booking started; tie those payments to this booking.
            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE payment SET saga_id = %s, updated_at = NOW() "
                        "WHERE itinerary_id = %s AND status = 'CAPTURED' AND purpose = ANY(%s) "
                        "RETURNING amount_inr, COALESCE(razorpay_payment_id, razorpay_order_id) AS ref",
                        (saga_id, itinerary_id, list(BOOKING_PURPOSES)),
                    )
                    paid = cur.fetchall()
                    if sum(float(p["amount_inr"]) for p in paid) + 0.005 < total_cost_inr:
                        raise RuntimeError("A payment for this plan was refunded while it was being booked.")
                    pay_ref = ", ".join(p["ref"] for p in paid) or "nothing to pay"
                    cur.execute(
                        "UPDATE saga_step SET state = 'COMPLETED', supplier_ref = %s, updated_at = NOW() WHERE step_id = %s",
                        (pay_ref, pay_step["step_id"]),
                    )
                    conn.commit()
            completed_steps.append(
                {"step_id": pay_step["step_id"], "step_type": "COLLECT_PAYMENT", "supplier_ref": pay_ref}
            )
        except Exception as pay_exc:
            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE saga_step SET state = 'FAILED', error_message = %s, updated_at = NOW() WHERE step_id = %s",
                        (str(pay_exc), pay_step["step_id"]),
                    )
                    conn.commit()
            raise

        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                for hid in completed_holds:
                    cur.execute("UPDATE slot_hold SET state = 'CONFIRMED' WHERE hold_id = %s", (hid,))
                cur.execute("UPDATE booking_saga SET state = 'CONFIRMED', finished_at = NOW() WHERE saga_id = %s", (saga_id,))
                cur.execute("UPDATE itinerary SET status = 'CONFIRMED' WHERE itinerary_id = %s", (itinerary_id,))
                cur.execute("UPDATE trip SET status = 'CONFIRMED' WHERE trip_id = %s", (trip_id,))
                conn.commit()

        return _fetch_saga_detail(saga_id, rolled_back=False, failure_reason=None)

    except Exception as exc:
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
        reason = "There are no longer enough seats in a timed-entry slot." if constraint == "chk_capacity_no_oversell" else str(exc)
        logger.warning("Booking %s rolled back: %s", saga_id, reason)
        _compensate_saga(saga_id, trip_id, completed_steps, reason)
        return _fetch_saga_detail(saga_id, rolled_back=True, failure_reason=reason)


def _undo_step(trip_id: int, saga_id: int, step: dict[str, Any], note: str) -> None:
    step_type, ref = step["step_type"], step["supplier_ref"]
    if step_type == "BOOK_HOTEL":
        cancel_hotel_liteapi(trip_id, saga_id, ref)
    elif step_type == "BOOK_FLIGHT":
        cancel_flight_duffel(trip_id, saga_id, ref)
    with get_pg_conn() as conn:
        if step_type == "HOLD_SLOT":
            conn.execute(
                "UPDATE slot_hold SET state = 'RELEASED' WHERE hold_id = %s AND state IN ('HELD', 'CONFIRMED')",
                (int(ref.split(":")[1]),),
            )
        conn.execute(
            "UPDATE saga_step SET state = 'COMPENSATED', error_message = %s, updated_at = NOW() WHERE step_id = %s",
            (note, step["step_id"]),
        )
        conn.commit()


def _compensate_saga(saga_id: int, trip_id: int, completed_steps: list[dict[str, Any]], reason: str) -> bool:
    """Undo finished steps newest first. Payments are refunded by payment_service, which owns them."""
    with get_pg_conn() as conn:
        conn.execute("UPDATE booking_saga SET state = 'COMPENSATING' WHERE saga_id = %s", (saga_id,))
        conn.commit()

    clean = True
    for step in reversed(completed_steps):
        try:
            _undo_step(trip_id, saga_id, step, f"Undone. {reason}")
        except Exception:
            clean = False
            logger.exception("Could not undo step %s of booking %s", step["step_id"], saga_id)

    with get_pg_conn() as conn:
        conn.execute(
            "UPDATE booking_saga SET state = %s, finished_at = NOW() WHERE saga_id = %s",
            ("ROLLED_BACK" if clean else "FAILED", saga_id),
        )
        conn.execute("UPDATE trip SET status = 'APPROVED' WHERE trip_id = %s AND status <> 'CANCELLED'", (trip_id,))
        conn.commit()
    return clean


def has_active_booking(itinerary_id: int) -> bool:
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM booking_saga WHERE itinerary_id = %s AND state NOT IN ('ROLLED_BACK', 'FAILED')",
            (itinerary_id,),
        ).fetchone() is not None


def cancel_confirmed_booking(itinerary_id: int, reason: str) -> int | None:
    """Undo a finished booking: cancel suppliers, free the seats, and put the plan back to approved."""
    with get_pg_conn() as conn:
        saga = conn.execute(
            "SELECT s.saga_id, i.trip_id FROM booking_saga s JOIN itinerary i USING (itinerary_id) "
            "WHERE s.itinerary_id = %s AND s.state = 'CONFIRMED'",
            (itinerary_id,),
        ).fetchone()
        if not saga:
            return None
        steps = conn.execute(
            "SELECT * FROM saga_step WHERE saga_id = %s AND state = 'COMPLETED' ORDER BY seq", (saga["saga_id"],)
        ).fetchall()
    _compensate_saga(saga["saga_id"], saga["trip_id"], steps, reason)
    with get_pg_conn() as conn:
        conn.execute(
            "UPDATE itinerary SET status = 'APPROVED' WHERE itinerary_id = %s AND status = 'CONFIRMED'", (itinerary_id,)
        )
        conn.commit()
    return int(saga["saga_id"])


def close_abandoned_sagas() -> int:
    """A booking cut off mid-way (server restart) must not hold seats or block a retry forever."""
    with get_pg_conn() as conn:
        rows = conn.execute(
            "SELECT s.saga_id, i.trip_id FROM booking_saga s JOIN itinerary i USING (itinerary_id) "
            "WHERE s.state NOT IN ('CONFIRMED', 'ROLLED_BACK', 'FAILED') AND s.started_at < NOW() - INTERVAL '10 minutes'"
        ).fetchall()
    for row in rows:
        with get_pg_conn() as conn:
            steps = conn.execute(
                "SELECT * FROM saga_step WHERE saga_id = %s AND state = 'COMPLETED' ORDER BY seq", (row["saga_id"],)
            ).fetchall()
        _compensate_saga(row["saga_id"], row["trip_id"], steps, "The booking was interrupted.")
    return len(rows)


def _fetch_saga_detail(saga_id: int, rolled_back: bool, failure_reason: str | None) -> dict[str, Any]:
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM booking_saga WHERE saga_id = %s", (saga_id,))
            saga = cur.fetchone()
            cur.execute("SELECT st.*, l.title AS leg_title FROM saga_step st LEFT JOIN itinerary_leg l USING (leg_id) WHERE st.saga_id = %s ORDER BY st.seq", (saga_id,))
            steps = cur.fetchall()
            cur.execute("SELECT * FROM payment WHERE saga_id = %s ORDER BY created_at DESC", (saga_id,))
            payments = cur.fetchall()
    return {"saga": saga, "steps": steps, "payments": payments, "rolled_back": rolled_back, "failure_reason": failure_reason}
