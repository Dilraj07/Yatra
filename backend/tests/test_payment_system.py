from concurrent.futures import ThreadPoolExecutor

import psycopg
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.payment_service import compute_razorpay_signature


def _login(client: TestClient, email: str, password: str = "yatra123") -> dict:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    data = res.json()
    return {"token": data["access_token"], "user": data["user"]}


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cleanup(trip_ids: list[int], conv_ids: list[int], slot_ids: list[int] | None = None) -> None:
    if not trip_ids and not conv_ids:
        return
    try:
        with psycopg.connect(settings.database_url) as conn:
            with conn.cursor() as cur:
                if conv_ids:
                    cur.execute("DELETE FROM chat_conversation WHERE conversation_id = ANY(%s)", (conv_ids,))
                if trip_ids:
                    cur.execute("DELETE FROM slot_hold WHERE leg_id IN (SELECT leg_id FROM itinerary_leg JOIN itinerary USING (itinerary_id) WHERE trip_id = ANY(%s))", (trip_ids,))
                    cur.execute("DELETE FROM booking_saga WHERE itinerary_id IN (SELECT itinerary_id FROM itinerary WHERE trip_id = ANY(%s))", (trip_ids,))
                    cur.execute("DELETE FROM payment WHERE trip_id = ANY(%s)", (trip_ids,))
                    cur.execute("DELETE FROM ledger_entry WHERE trip_id = ANY(%s)", (trip_ids,))
                    cur.execute("DELETE FROM expense WHERE trip_id = ANY(%s)", (trip_ids,))
                    cur.execute("DELETE FROM trip WHERE trip_id = ANY(%s)", (trip_ids,))
                if slot_ids:
                    cur.execute("DELETE FROM capacity_slot WHERE slot_id = ANY(%s)", (slot_ids,))
                conn.commit()
    except Exception:
        pass


def test_trip_tabs_and_ticket_holds_are_scoped_by_membership():
    trips = []
    slots = []
    hold_ids = []
    try:
        with TestClient(app) as client:
            owners = [_login(client, email) for email in ("arya@yatra.local", "dilraj@yatra.local")]
            headers = [_headers(user["token"]) for user in owners]
            shared = _login(client, "aarush@yatra.local")
            shared_headers = _headers(shared["token"])
            desk = _headers(_login(client, "operator@asi.gov.in")["token"])

            for index, auth in enumerate(headers):
                response = client.post("/api/trips", headers=auth, json={
                    "title": f"Trip scope test {index}", "start_date": "2027-08-01", "end_date": "2027-08-03",
                })
                assert response.status_code == 201, response.text
                trip_id = response.json()["trip_id"]
                trips.append(trip_id)
                assert client.post(f"/api/trips/{trip_id}/members", headers=auth, json={
                    "user_id": shared["user"]["user_id"], "role": "MEMBER",
                    "budget_ceiling": 20000, "joining_city": "Bengaluru",
                }).status_code == 201
                itinerary = client.post("/api/itineraries", headers=auth, json={
                    "trip_id": trip_id, "summary": f"Private itinerary {index}",
                })
                assert itinerary.status_code == 201, itinerary.text
                itinerary_id = itinerary.json()["itinerary_id"]
                start, end = "2027-08-02T10:00:00+05:30", "2027-08-02T11:00:00+05:30"
                new_slot = {
                    "poi_id": 3, "circuit": f"Trip scope test {trip_id}", "window_start": start,
                    "window_end": end, "capacity_total": 5, "price_inr": 600,
                }
                assert client.post("/api/inventory/slots", headers=auth, json=new_slot).status_code == 403  # travellers cannot
                slot = client.post("/api/inventory/slots", headers=desk, json=new_slot)
                assert slot.status_code == 201, slot.text
                slot_id = slot.json()["slot_id"]
                slots.append(slot_id)
                leg = client.post(f"/api/itineraries/{itinerary_id}/legs", headers=auth, json={
                    "kind": "ATTRACTION", "title": f"Private attraction {index}", "slot_id": slot_id,
                    "span_start": start, "span_end": end,
                })
                assert leg.status_code == 201, leg.text
                hold = client.post("/api/inventory/holds", headers=auth, json={
                    "slot_id": slot_id, "leg_id": leg.json()["leg_id"], "seats": 2,
                })
                assert hold.status_code == 201, hold.text
                hold_ids.append(hold.json()["hold_id"])

            assert client.get("/api/trips").status_code == 401
            for index, auth in enumerate(headers):
                result = client.get("/api/trips", headers=auth)
                own_trip, other_trip = trips[index], trips[1 - index]
                visible = {trip["trip_id"] for trip in result.json()}
                assert own_trip in visible and other_trip not in visible
                for path in (
                    f"/api/trips/{other_trip}", f"/api/itineraries/trip/{other_trip}",
                    f"/api/itineraries/trip/{other_trip}/snapshot", f"/api/voting/trip/{other_trip}",
                    f"/api/expenses/trip/{other_trip}", f"/api/payments/trip/{other_trip}",
                    f"/api/saga/trip/{other_trip}", f"/api/inventory/trip/{other_trip}/slots",
                    f"/api/inventory/holds?trip_id={other_trip}",
                ):
                    assert client.get(path, headers=auth).status_code == 404, path
                assert client.post(f"/api/inventory/holds/{hold_ids[1 - index]}/release", headers=auth).status_code == 404
                own_slots = client.get(f"/api/inventory/trip/{own_trip}/slots", headers=shared_headers).json()
                own_holds = client.get(f"/api/inventory/holds?trip_id={own_trip}", headers=shared_headers).json()
                assert [slot["slot_id"] for slot in own_slots] == [slots[index]]
                assert [hold["hold_id"] for hold in own_holds] == [hold_ids[index]]
    finally:
        _cleanup(trips, [], slots)


def test_goal3_payment_lifecycle_hmac_saga_and_settlement(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
    monkeypatch.setattr(settings, "allow_sandbox_fallback", True)
    created_trips: list[int] = []
    created_convs: list[int] = []
    created_slots: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            u3 = _login(client, "aarush@yatra.local")
            h1 = _headers(u1["token"])
            h2 = _headers(u2["token"])
            h3 = _headers(u3["token"])

            # Create 2-member trip
            trip_res = client.post(
                "/api/trips",
                headers=h1,
                json={
                    "title": "Pytest Goal3 Payment Trip",
                    "start_date": "2027-07-10",
                    "end_date": "2027-07-13",
                    "quorum_pct": 60,
                    "budget_ceiling": 20000,
                    "joining_city": "Bengaluru",
                },
            )
            assert trip_res.status_code == 201, trip_res.text
            trip_id = trip_res.json()["trip_id"]
            created_trips.append(trip_id)

            assert (
                client.post(
                    f"/api/trips/{trip_id}/members",
                    headers=h1,
                    json={
                        "user_id": u2["user"]["user_id"],
                        "role": "MEMBER",
                        "budget_ceiling": 20000,
                        "joining_city": "Delhi",
                    },
                ).status_code
                in (200, 201)
            )

            chat_res = client.get(f"/api/chat/trip/{trip_id}", headers=h1)
            assert chat_res.status_code == 200
            conv_id = chat_res.json()["conversation_id"]
            created_convs.append(conv_id)

            # Draft plan via Copilot
            draft_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot plan a Hampi trip by train"},
            )
            assert draft_msg.status_code == 201
            snap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            itin_id = snap["active_itinerary"]["itinerary_id"]
            attraction = next(leg for leg in snap["active_itinerary"]["legs"] if leg["kind"] == "ATTRACTION")
            slot_start = "2027-07-12T20:00:00+05:30"
            slot_end = "2027-07-12T21:00:00+05:30"
            slot = client.post("/api/inventory/slots", headers=_headers(_login(client, "operator@asi.gov.in")["token"]), json={
                "poi_id": 3, "circuit": f"Payment test {trip_id}", "window_start": slot_start,
                "window_end": slot_end, "capacity_total": 2, "price_inr": 600,
            })
            assert slot.status_code == 201, slot.text
            slot_id = slot.json()["slot_id"]
            created_slots.append(slot_id)
            updated = client.patch(f"/api/itineraries/legs/{attraction['leg_id']}", headers=h1, json={
                "poi_id": 3, "slot_id": slot_id, "span_start": slot_start, "span_end": slot_end,
            })
            assert updated.status_code == 200, updated.text
            expected_total = float(snap["readiness"]["total_cost_inr"])
            assert expected_total > 0

            # 1) Unapproved (DRAFT) itinerary CANNOT be paid for booking (409)
            blocked_order = client.post(
                "/api/payments/orders",
                headers=h1,
                json={"trip_id": trip_id, "itinerary_id": itin_id, "purpose": "ITINERARY_BOOKING"},
            )
            assert blocked_order.status_code == 409

            # Non-member cannot create order (400)
            non_member = client.post(
                "/api/payments/orders",
                headers=h3,
                json={"trip_id": trip_id, "amount_inr": 500, "purpose": "PER_MEMBER_SHARE"},
            )
            assert non_member.status_code == 400

            # Approve plan unanimously via chat
            prop = client.post(f"/api/chat/conversations/{conv_id}/plan/propose", headers=h1).json()["proposal"]
            pid = prop["proposal_id"]
            client.post(f"/api/chat/conversations/{conv_id}/plan/vote", headers=h1, json={"proposal_id": pid, "choice": "APPROVE"})
            client.post(f"/api/chat/conversations/{conv_id}/plan/vote", headers=h2, json={"proposal_id": pid, "choice": "APPROVE"})
            fin = client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1)
            assert fin.status_code == 200

            # 2) Tampered HMAC signature fails verification and marks order FAILED
            bad_ord = client.post(
                "/api/payments/orders",
                headers=h1,
                json={"trip_id": trip_id, "itinerary_id": itin_id, "purpose": "ITINERARY_BOOKING"},
            )
            assert bad_ord.status_code == 201, bad_ord.text
            bad_order_id = bad_ord.json()["order_id"]
            assert abs(bad_ord.json()["amount_inr"] - expected_total) < 0.01

            bad_verify = client.post(
                "/api/payments/verify",
                headers=h1,
                json={
                    "razorpay_order_id": bad_order_id,
                    "razorpay_payment_id": "pay_tampered_001",
                    "razorpay_signature": "0000tamperedsignature0000",
                    "payment_method": "Google Pay (GPay)",
                },
            )
            assert bad_verify.status_code == 400

            # 3) Valid HMAC-SHA256 verification + Concurrent double-verify race -> [200, 409]
            good_ord = client.post(
                "/api/payments/orders",
                headers=h1,
                json={"trip_id": trip_id, "itinerary_id": itin_id, "purpose": "ITINERARY_BOOKING"},
            )
            assert good_ord.status_code == 201
            order_id = good_ord.json()["order_id"]
            pay_id = "pay_gpay_GOAL3TEST"
            sig = compute_razorpay_signature(order_id, pay_id)

            def race_verify():
                return client.post(
                    "/api/payments/verify",
                    headers=h1,
                    json={
                        "razorpay_order_id": order_id,
                        "razorpay_payment_id": pay_id,
                        "razorpay_signature": sig,
                        "payment_method": "Google Pay (GPay)",
                        "execute_booking": True,
                    },
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                v_results = list(pool.map(lambda _: race_verify(), range(2)))
            assert sorted(r.status_code for r in v_results) == [200, 409]
            winner = next(r.json() for r in v_results if r.status_code == 200)
            assert winner["payment"]["status"] == "CAPTURED"
            assert winner["saga"]["saga"]["state"] == "CONFIRMED"
            assert winner["payment"]["saga_id"] == winner["saga"]["saga"]["saga_id"]

            # Itinerary is now CONFIRMED & chat received Payment & Booking Confirmed message
            snap_after = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            assert snap_after["active_itinerary"]["status"] == "CONFIRMED"
            msgs = client.get(f"/api/chat/conversations/{conv_id}/messages", headers=h1).json()["messages"]
            assert any("Payment & Booking Confirmed" in m["body"] for m in msgs)

            # 4) Expense settlement payment records balanced ledger + captured payment
            # First record an expense paid by Dilraj so Arya owes half (1000)
            exp_res = client.post(
                "/api/expenses",
                headers=h1,
                json={
                    "trip_id": trip_id,
                    "payer_id": u1["user"]["user_id"],
                    "description": "Group cab advance",
                    "amount": 2000,
                    "currency": "INR",
                    "fx_to_inr": 1.0,
                    "rule": "EQUAL",
                },
            )
            assert exp_res.status_code == 201
            settle_ord = client.post(
                "/api/payments/orders",
                headers=h2,
                json={
                    "trip_id": trip_id,
                    "amount_inr": 1000,
                    "purpose": "EXPENSE_SETTLEMENT",
                    "payee_user_id": u1["user"]["user_id"],
                    "description": "Arya settles cab split",
                },
            )
            assert settle_ord.status_code == 201
            s_oid = settle_ord.json()["order_id"]
            s_pid = "pay_hdfc_SETTLE01"
            s_sig = compute_razorpay_signature(s_oid, s_pid)
            s_ver = client.post(
                "/api/payments/verify",
                headers=h2,
                json={
                    "razorpay_order_id": s_oid,
                    "razorpay_payment_id": s_pid,
                    "razorpay_signature": s_sig,
                    "payment_method": "HDFC Bank NetBanking",
                    "execute_booking": False,
                },
            )
            assert s_ver.status_code == 200, s_ver.text
            assert s_ver.json()["expense"] is not None

            fin_after = client.get(f"/api/expenses/trip/{trip_id}", headers=h1).json()
            # The manual expense is settled; only the half of the group booking is still owed.
            assert [t["amount_inr"] for t in fin_after["settlements"]] == [round(expected_total / 2, 2)]

            # 5) Summary & Refund lifecycle
            assert client.get(f"/api/payments/trip/{trip_id}").status_code == 401
            summary = client.get(f"/api/payments/trip/{trip_id}", headers=h1).json()
            assert abs(summary["total_captured_inr"] - (expected_total + 1000.0)) < 0.01

            # 6) Razorpay Webhook signature verification & idempotency
            import hashlib, hmac, json
            wh_order = client.post(
                "/api/payments/orders",
                headers=h2,
                json={
                    "trip_id": trip_id,
                    "purpose": "EXPENSE_SETTLEMENT",
                    "payee_user_id": u1["user"]["user_id"],
                    "amount_inr": 250.0,
                    "payment_method": "UPI",
                },
            )
            assert wh_order.status_code == 201, wh_order.text
            wh_oid = wh_order.json()["order_id"]
            wh_body = json.dumps({
                "event": "payment.captured",
                "payload": {"payment": {"entity": {"id": "pay_wh_001", "order_id": wh_oid, "method": "upi"}}},
            }).encode("utf-8")
            assert client.post(
                "/api/payments/webhook",
                content=wh_body,
                headers={"X-Razorpay-Signature": "bad_sig", "Content-Type": "application/json"},
            ).status_code == 400
            wh_secret = (settings.razorpay_webhook_secret or settings.razorpay_key_secret or "yatra_rzp_test").encode("utf-8")
            wh_sig = hmac.new(wh_secret, wh_body, hashlib.sha256).hexdigest()
            wh_ok = client.post(
                "/api/payments/webhook",
                content=wh_body,
                headers={"X-Razorpay-Signature": wh_sig, "Content-Type": "application/json"},
            )
            assert wh_ok.status_code == 200, wh_ok.text
            assert wh_ok.json()["status"] == "captured"
            wh_dup = client.post(
                "/api/payments/webhook",
                content=wh_body,
                headers={"X-Razorpay-Signature": wh_sig, "Content-Type": "application/json"},
            )
            assert wh_dup.status_code == 200
            assert wh_dup.json()["status"] == "already_captured"

            cap_payment_id = s_ver.json()["payment"]["payment_id"]
            rf_res = client.post(
                f"/api/payments/{cap_payment_id}/refund",
                headers=h2,
                json={"reason": "Test refund"},
            )
            assert rf_res.status_code == 200
            assert rf_res.json()["payment"]["status"] == "REFUNDED"
            # Double refund rejected (409)
            assert (
                client.post(f"/api/payments/{cap_payment_id}/refund", headers=h2).status_code
                == 409
            )
    finally:
        _cleanup(created_trips, created_convs, created_slots)


def test_booking_payments_show_up_in_expenses_and_leave_on_refund(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
    monkeypatch.setattr(settings, "allow_sandbox_fallback", True)
    trips: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            h1 = _headers(u1["token"])
            trip_id = client.post("/api/trips", headers=h1, json={
                "title": "Pytest booking ledger", "start_date": "2027-09-01", "end_date": "2027-09-03",
            }).json()["trip_id"]
            trips.append(trip_id)
            client.post(f"/api/trips/{trip_id}/members", headers=h1, json={
                "user_id": u2["user"]["user_id"], "role": "MEMBER", "budget_ceiling": 20000, "joining_city": "Bengaluru",
            })
            itin_id = client.post("/api/itineraries", headers=h1, json={"trip_id": trip_id, "summary": "Plan"}).json()["itinerary_id"]
            leg = client.post(f"/api/itineraries/{itin_id}/legs", headers=h1, json={
                "kind": "ACTIVITY", "title": "Walk", "est_cost_inr": 1000,
                "span_start": "2027-09-01T10:00:00+05:30", "span_end": "2027-09-01T11:00:00+05:30",
            })
            assert leg.status_code == 201, leg.text

            def finances() -> tuple[list[float], dict[int, float]]:
                data = client.get(f"/api/expenses/trip/{trip_id}", headers=h1).json()
                return (
                    [float(e["amount"]) for e in data["expenses"]],
                    {b["user_id"]: float(b["net_balance_inr"]) for b in data["balances"]},
                )

            def pay(purpose: str, ref: str) -> int:
                order = client.post("/api/payments/orders", headers=h1, json={
                    "trip_id": trip_id, "itinerary_id": itin_id, "purpose": purpose,
                })
                assert order.status_code == 201, order.text
                order_id = order.json()["order_id"]
                done = client.post("/api/payments/verify", headers=h1, json={
                    "razorpay_order_id": order_id, "razorpay_payment_id": ref,
                    "razorpay_signature": compute_razorpay_signature(order_id, ref), "execute_booking": True,
                })
                assert done.status_code == 200, done.text
                return done.json()["payment"]["payment_id"]

            me, other = u1["user"]["user_id"], u2["user"]["user_id"]

            # Nobody pays before the group has agreed.
            early = client.post("/api/payments/orders", headers=h1, json={
                "trip_id": trip_id, "itinerary_id": itin_id, "purpose": "PER_MEMBER_SHARE",
            })
            assert early.status_code == 409

            proposal = client.post("/api/voting/proposals", headers=h1, json={"trip_id": trip_id, "itinerary_id": itin_id}).json()
            for auth in (h1, _headers(u2["token"])):
                client.post(f"/api/voting/proposals/{proposal['proposal_id']}/vote", headers=auth, json={"choice": "APPROVE"})
            approved = client.post(f"/api/voting/itineraries/{itin_id}/approve", headers=h1)
            assert approved.status_code == 200, approved.text

            # Paying only your own share is listed, nobody owes anybody, and nothing is booked yet.
            pay("PER_MEMBER_SHARE", f"pay_share_{trip_id}")
            amounts, balances = finances()
            assert amounts == [500.0]
            assert balances[me] == 0 and balances[other] == 0
            assert client.get(f"/api/itineraries/trip/{trip_id}", headers=h1).json()[0]["status"] == "APPROVED"

            # A booking that fails part-way is undone, and the money already paid stays put.
            rehearsal = client.post("/api/saga/execute", headers=h1, json={"itinerary_id": itin_id, "simulate_failure_at": "PAYMENT"})
            assert rehearsal.status_code == 200, rehearsal.text
            assert rehearsal.json()["saga"]["state"] == "ROLLED_BACK"
            assert finances()[0] == [500.0]

            # Covering the rest pays only for the other member, who then owes it, and books the trip.
            booking = pay("ITINERARY_BOOKING", f"pay_group_{trip_id}")
            amounts, balances = finances()
            assert sorted(amounts) == [500.0, 500.0]
            assert balances[me] == 500.0 and balances[other] == -500.0
            assert client.get(f"/api/itineraries/trip/{trip_id}", headers=h1).json()[0]["status"] == "CONFIRMED"

            log = client.get(f"/api/audit/postgres-log?trip_id={trip_id}", headers=h1).json()
            assert {"itinerary", "payment", "saga_step"} <= {row["table_name"] for row in log}

            refund = client.post(f"/api/payments/{booking}/refund", headers=h1, json={"reason": "test"})
            assert refund.status_code == 200, refund.text
            # Refunding a booked trip cancels it, so everyone gets their money back.
            amounts, balances = finances()
            assert amounts == []
            assert balances[me] == 0 and balances[other] == 0
            assert client.get(f"/api/itineraries/trip/{trip_id}", headers=h1).json()[0]["status"] == "APPROVED"
    finally:
        _cleanup(trips, [])


def test_only_the_person_who_owes_can_settle(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
    monkeypatch.setattr(settings, "allow_sandbox_fallback", True)
    trips: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            h1, h2 = _headers(u1["token"]), _headers(u2["token"])
            owed, debtor = u1["user"]["user_id"], u2["user"]["user_id"]
            trip_id = client.post("/api/trips", headers=h1, json={
                "title": "Pytest settle", "start_date": "2027-10-01", "end_date": "2027-10-03",
            }).json()["trip_id"]
            trips.append(trip_id)
            client.post(f"/api/trips/{trip_id}/members", headers=h1, json={
                "user_id": debtor, "role": "MEMBER", "budget_ceiling": 20000, "joining_city": "Bengaluru",
            })
            added = client.post("/api/expenses", headers=h1, json={
                "trip_id": trip_id, "payer_id": owed, "description": "Lunch", "amount": 200,
            })
            assert added.status_code == 201, added.text

            def settle(auth: dict, payee: int) -> int:
                return client.post("/api/payments/orders", headers=auth, json={
                    "trip_id": trip_id, "amount_inr": 100, "purpose": "EXPENSE_SETTLEMENT", "payee_user_id": payee,
                }).status_code

            assert settle(h1, owed) == 400  # the person owed cannot "pay" the debt to themselves
            assert settle(h1, debtor) == 400  # nor pay someone they do not owe
            assert settle(h2, owed) == 201
    finally:
        _cleanup(trips, [])
