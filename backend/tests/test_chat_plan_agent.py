from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import psycopg
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.db import _MIGRATIONS_DIR
from app.main import app


# Ticket slots are published for the next 90 days, so test trips sit inside that window.
START = date.today() + timedelta(days=30)
END = START + timedelta(days=3)


def _login(client: TestClient, email: str, password: str = "yatra123") -> dict:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    data = res.json()
    return {"token": data["access_token"], "user": data["user"]}


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cleanup(trip_ids: list[int], conv_ids: list[int]) -> None:
    if not trip_ids and not conv_ids:
        return
    try:
        with psycopg.connect(settings.database_url) as conn:
            with conn.cursor() as cur:
                if conv_ids:
                    cur.execute("DELETE FROM chat_conversation WHERE conversation_id = ANY(%s)", (conv_ids,))
                if trip_ids:
                    cur.execute("DELETE FROM trip WHERE trip_id = ANY(%s)", (trip_ids,))
                conn.commit()
    except Exception:
        pass


def _create_two_member_trip(client: TestClient, h1: dict[str, str], u2: dict, title: str) -> tuple[int, int]:
    trip_res = client.post(
        "/api/trips",
        headers=h1,
        json={
            "title": title,
            "start_date": str(START),
            "end_date": str(END),
            "quorum_pct": 60,
            "budget_ceiling": 18000,
            "joining_city": "Bengaluru",
        },
    )
    assert trip_res.status_code == 201, trip_res.text
    trip_id = trip_res.json()["trip_id"]

    add_m = client.post(
        f"/api/trips/{trip_id}/members",
        headers=h1,
        json={
            "user_id": u2["user"]["user_id"],
            "role": "MEMBER",
            "budget_ceiling": 18000,
            "joining_city": "Delhi",
        },
    )
    assert add_m.status_code in (200, 201), add_m.text

    trip_chat = client.get(f"/api/chat/trip/{trip_id}", headers=h1)
    assert trip_chat.status_code == 200, trip_chat.text
    conv_id = trip_chat.json()["conversation_id"]
    return trip_id, conv_id


def test_chat_plan_agent_full_lifecycle():
    created_trips: list[int] = []
    created_convs: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            h1 = _headers(u1["token"])
            h2 = _headers(u2["token"])

            trip_id, conv_id = _create_two_member_trip(client, h1, u2, "Pytest Agra Rail Plan")
            created_trips.append(trip_id)
            created_convs.append(conv_id)

            # 0) Casual chat stays silent (agent only responds when called or on clear tasks)
            for casual in (
                "Hey everyone, what time should we grab lunch?",
                "Anyone bringing a power bank for the trip?",
                "I think mornings are best for sightseeing.",
            ):
                casual_msg = client.post(
                    f"/api/chat/conversations/{conv_id}/messages",
                    headers=h1,
                    json={"body": casual},
                )
                assert casual_msg.status_code == 201
                assert casual_msg.json()["agent_message"] is None
                assert casual_msg.json()["proposed_task"] is None
                assert casual_msg.json()["plan_action"] is None

            # 1) A member can draft, even if they suggest a date outside the trip window.
            original_trip = client.get(f"/api/trips/{trip_id}", headers=h1).json()["trip"]
            later = END + timedelta(days=7)
            draft_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h2,
                json={"body": f"@copilot plan a 4-day trip to Agra starting {later} by train under 60000"},
            )
            assert draft_msg.status_code == 201, draft_msg.text
            agent_body = draft_msg.json()["agent_message"]["body"]
            assert "**Plan v" in agent_body
            assert "Train" in agent_body or "TRANSFER" in agent_body
            assert len(agent_body.splitlines()) <= 7

            snap1 = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            for field in ("start_date", "end_date", "group_budget_inr"):
                assert snap1["trip"][field] == original_trip[field]
            assert snap1["readiness"]["has_itinerary"] is True
            assert snap1["readiness"]["leg_count"] >= 2
            assert any(l["kind"] == "TRANSFER" for l in snap1["active_itinerary"]["legs"])

            # 1b) Conversational follow-up ("by plane" then "by car") updates DRAFT transport leg directly
            followup_plane = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "by plane"},
            )
            assert followup_plane.status_code == 201, followup_plane.text
            assert followup_plane.json()["proposed_task"] is None
            assert "Flight" in followup_plane.json()["agent_message"]["body"]
            snap1b = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            assert any(l["kind"] == "FLIGHT" for l in snap1b["active_itinerary"]["legs"])

            followup_car = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "make it by car"},
            )
            assert followup_car.status_code == 201
            assert followup_car.json()["proposed_task"] is None
            assert "Car" in followup_car.json()["agent_message"]["body"]

            # Flying leaves free days, so there is room for another visit
            client.post(f"/api/chat/conversations/{conv_id}/messages", headers=h1, json={"body": "make it by plane"})

            # 2) Propose adding a seeded POI spot + holding tickets
            spot_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot add Agra Fort Diwan-i-Khas Circuit to plan and hold tickets"},
            )
            assert spot_msg.status_code == 201, spot_msg.text
            pa = spot_msg.json()["plan_action"]
            assert pa is not None
            assert pa["action_type"] == "ADD_SPOT"
            assert pa["status"] == "PENDING_CONFIRMATION"
            action_id = pa["action_id"]

            # Race confirm twice -> strictly one 200 and one 409
            def race_confirm(headers):
                return client.post(
                    f"/api/chat/plan-actions/{action_id}/respond",
                    headers=headers,
                    json={"action": "CONFIRM"},
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                res_list = list(pool.map(race_confirm, [h1, h1]))
            assert sorted(r.status_code for r in res_list) == [200, 409]
            winner = next(r.json() for r in res_list if r.status_code == 200)
            assert winner["created_leg"] is not None
            leg_id = winner["created_leg"]["leg_id"]
            hold_id = winner["hold"]["hold_id"]
            assert winner["hold"] is not None
            assert winner["hold"]["state"] == "HELD"

            # 3) A ticketed visit has a fixed time, so moving it is refused with the reason
            fixed = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot move leg #{leg_id} to 4 pm"},
            ).json()
            assert fixed["plan_action"] is None
            assert "fixed ticket time" in fixed["agent_message"]["body"]

            # An untimed stop can be moved, once confirmed
            free = client.post(f"/api/itineraries/{winner['created_leg']['itinerary_id']}/legs", headers=h1, json={
                "kind": "ACTIVITY", "title": "Marble workshop", "est_cost_inr": 0,
                "span_start": f"{START + timedelta(days=1)}T19:30:00+05:30", "span_end": f"{START + timedelta(days=1)}T20:00:00+05:30",
            })
            assert free.status_code == 201, free.text
            resched_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot move leg #{free.json()['leg_id']} to 8:15 pm"},
            )
            assert resched_msg.status_code == 201
            r_pa = resched_msg.json()["plan_action"]
            assert r_pa["action_type"] == "RESCHEDULE_SPOT"
            r_conf = client.post(
                f"/api/chat/plan-actions/{r_pa['action_id']}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert r_conf.status_code == 200, r_conf.text

            # 4) Remove the added leg via chat proposal & confirm (also releases hold)
            rem_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot remove leg #{leg_id} from plan"},
            )
            assert rem_msg.status_code == 201
            rem_pa = rem_msg.json()["plan_action"]
            assert rem_pa["action_type"] == "REMOVE_SPOT"
            rem_conf = client.post(
                f"/api/chat/plan-actions/{rem_pa['action_id']}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert rem_conf.status_code == 200, rem_conf.text
            holds = client.get(f"/api/inventory/holds?trip_id={trip_id}", headers=h1).json()
            assert next(h for h in holds if h["hold_id"] == hold_id)["state"] == "RELEASED"

            # 5) The vote needs 60% of 2 members, which is both of them
            prop_res = client.post(f"/api/chat/conversations/{conv_id}/plan/propose", headers=h2)
            assert prop_res.status_code == 200, prop_res.text
            proposal_id = prop_res.json()["proposal"]["proposal_id"]

            # Partial approval (1/2) -> no chat spam, finalize blocked (409)
            v1 = client.post(
                f"/api/chat/conversations/{conv_id}/plan/vote",
                headers=h1,
                json={"proposal_id": proposal_id, "choice": "APPROVE"},
            )
            assert v1.status_code == 200
            assert v1.json()["agent_message"] is None
            assert v1.json()["readiness"]["quorum_met"] is False

            fin_blocked = client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1)
            assert fin_blocked.status_code == 409

            # Rejection by member 2 -> announces rejection, finalize still blocked (409)
            v2_rej = client.post(
                f"/api/chat/conversations/{conv_id}/plan/vote",
                headers=h2,
                json={"proposal_id": proposal_id, "choice": "REJECT"},
            )
            assert v2_rej.status_code == 200
            assert v2_rej.json()["agent_message"] is not None
            assert v2_rej.json()["readiness"]["quorum_met"] is False
            assert client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1).status_code == 409

            # Second member switches to APPROVE -> 2/2 accepted -> finalize succeeds
            v2 = client.post(
                f"/api/chat/conversations/{conv_id}/plan/vote",
                headers=h2,
                json={"proposal_id": proposal_id, "choice": "APPROVE"},
            )
            assert v2.status_code == 200
            assert v2.json()["agent_message"] is not None
            assert v2.json()["readiness"]["quorum_met"] is True

            assert client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h2).status_code == 403
            itinerary_id = snap1["active_itinerary"]["itinerary_id"]
            assert client.post(f"/api/voting/itineraries/{itinerary_id}/approve", headers=h2).status_code == 403
            member_finish = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h2,
                json={"body": "@copilot finish the vote"},
            )
            assert member_finish.status_code == 201
            assert member_finish.json()["plan_action"] is None
            assert "Only the trip organizer can finish the vote" in member_finish.json()["agent_message"]["body"]

            fin_ok = client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1)
            assert fin_ok.status_code == 200, fin_ok.text
            assert fin_ok.json()["itinerary"]["status"] == "APPROVED"
    finally:
        _cleanup(created_trips, created_convs)


def test_goal1_rbac_oversell_gist_overlap_holds_and_realtime():
    created_trips: list[int] = []
    created_convs: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            u3 = _login(client, "aarush@yatra.local")
            h1 = _headers(u1["token"])
            h2 = _headers(u2["token"])
            h3 = _headers(u3["token"])

            trip_id, conv_id = _create_two_member_trip(client, h1, u2, "Pytest Goal1 Rigorous Edge")
            created_trips.append(trip_id)
            created_convs.append(conv_id)

            # Draft initial plan
            d_res = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot plan a 4 day trip to Agra by flight"},
            )
            assert d_res.status_code == 201
            snap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            itin_id = snap["active_itinerary"]["itinerary_id"]
            existing_leg = snap["active_itinerary"]["legs"][0]

            # 1) Non-member (Aarush) blocked from listing or responding to plan actions (403)
            assert client.get(f"/api/chat/conversations/{conv_id}/plan-actions", headers=h3).status_code == 403

            # A full plan says what is in the way instead of offering something that cannot be confirmed
            full = client.post(
                f"/api/chat/conversations/{conv_id}/messages", headers=h1, json={"body": "@copilot add Agra Fort to plan"},
            ).json()
            assert full["plan_action"] is None and "clashes with" in full["agent_message"]["body"]
            for leg in snap["active_itinerary"]["legs"]:
                if leg["kind"] == "ATTRACTION" and not leg["slot_id"]:
                    assert client.delete(f"/api/itineraries/legs/{leg['leg_id']}", headers=h1).status_code in (200, 204)

            # 2) Regular MEMBER (Arya) cannot confirm Dilraj's ADD_SPOT proposal (403)
            spot_res = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot add Agra Fort to plan"},
            )
            assert spot_res.status_code == 201
            spot_aid = spot_res.json()["plan_action"]["action_id"]
            assert (
                client.post(
                    f"/api/chat/plan-actions/{spot_aid}/respond",
                    headers=h2,
                    json={"action": "CONFIRM"},
                ).status_code
                == 403
            )

            # 3) GiST Overlap (23P01 -> 409) when auto_resolve_conflict=False against existing leg window
            overlap_start = existing_leg["span_start"]
            overlap_end = existing_leg["span_end"]
            conflict_res = client.post(
                f"/api/chat/plan-actions/{spot_aid}/respond",
                headers=h1,
                json={
                    "action": "CONFIRM",
                    "span_start": overlap_start,
                    "span_end": overlap_end,
                    "auto_resolve_conflict": False,
                },
            )
            assert conflict_res.status_code == 409

            # Dismissing the action marks it REJECTED and blocks further confirmation (409)
            rej_res = client.post(
                f"/api/chat/plan-actions/{spot_aid}/respond",
                headers=h1,
                json={"action": "REJECT"},
            )
            assert rej_res.status_code == 200
            assert rej_res.json()["plan_action"]["status"] == "REJECTED"
            assert (
                client.post(
                    f"/api/chat/plan-actions/{spot_aid}/respond",
                    headers=h1,
                    json={"action": "CONFIRM"},
                ).status_code
                == 409
            )

            # 4) Standalone Ticket Hold + Oversell Protection + Release Hold
            slots_before = client.get("/api/inventory/slots").json()
            fort_slot = next(s for s in slots_before if s["slot_id"] == spot_res.json()["plan_action"]["slot_id"])

            # The assistant refuses an impossible count before offering anything to confirm
            over_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot hold 999 tickets for Agra Fort"},
            )
            assert over_msg.status_code == 201
            assert over_msg.json()["plan_action"] is None
            assert "999 seats is too many" in over_msg.json()["agent_message"]["body"]

            # PostgreSQL refuses it too (chk_capacity_no_oversell, 23514 -> 409) when asked directly
            itin_leg = client.post(f"/api/itineraries/{itin_id}/legs", headers=h1, json={
                "kind": "ATTRACTION", "title": "Agra Fort", "slot_id": fort_slot["slot_id"],
                "span_start": fort_slot["window_start"], "span_end": fort_slot["window_end"],
            })
            assert itin_leg.status_code == 201, itin_leg.text
            over_resp = client.post("/api/inventory/holds", headers=h1, json={
                "slot_id": fort_slot["slot_id"], "leg_id": itin_leg.json()["leg_id"], "seats": 999,
            })
            assert over_resp.status_code == 409, over_resp.text
            assert over_resp.json()["detail"]["constraint"] == "chk_capacity_no_oversell"

            # Valid hold (2 seats) + real-time WS broadcast check
            with client.websocket_connect("/api/chat/live", subprotocols=["yatra.chat", f"bearer.{u2['token']}"]) as sock2:
                init_evt = sock2.receive_json()
                assert init_evt["event"] == "connected"

                hold_msg = client.post(
                    f"/api/chat/conversations/{conv_id}/messages",
                    headers=h1,
                    json={"body": "@copilot hold 2 tickets for Agra Fort"},
                )
                assert hold_msg.status_code == 201
                hold_aid = hold_msg.json()["plan_action"]["action_id"]
                # The held slot is the visit already in the plan, not some other time
                held_slot = hold_msg.json()["plan_action"]["slot_id"]
                fort_slot = next(x for x in slots_before if x["slot_id"] == held_slot)
                assert held_slot in {l["slot_id"] for l in snap["active_itinerary"]["legs"]}

                hold_conf = client.post(
                    f"/api/chat/plan-actions/{hold_aid}/respond",
                    headers=h1,
                    json={"action": "CONFIRM"},
                )
                assert hold_conf.status_code == 200, hold_conf.text
                hold_id = hold_conf.json()["hold"]["hold_id"]

                seen_events = set()
                for _ in range(10):
                    evt = sock2.receive_json()
                    seen_events.add(evt["event"])
                    if "hold_updated" in seen_events and "plan_action_updated" in seen_events:
                        break
                assert "plan_action_new" in seen_events
                assert "hold_updated" in seen_events
                assert "plan_action_updated" in seen_events

            slots_after_hold = client.get("/api/inventory/slots").json()
            fort_after_hold = next(s for s in slots_after_hold if int(s["slot_id"]) == int(fort_slot["slot_id"]))
            assert int(fort_after_hold["seats_taken"]) == int(fort_slot["seats_taken"]) + 2

            # Release ticket hold via chat
            rel_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot release ticket hold #{hold_id}"},
            )
            assert rel_msg.status_code == 201
            rel_aid = rel_msg.json()["plan_action"]["action_id"]
            rel_conf = client.post(
                f"/api/chat/plan-actions/{rel_aid}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert rel_conf.status_code == 200, rel_conf.text
            assert rel_conf.json()["hold"]["state"] == "RELEASED"

            slots_after_rel = client.get("/api/inventory/slots").json()
            fort_after_rel = next(s for s in slots_after_rel if int(s["slot_id"]) == int(fort_slot["slot_id"]))
            assert int(fort_after_rel["seats_taken"]) == int(fort_slot["seats_taken"])

            # A 38-hour train would miss a ticketed visit, so the switch is not even offered
            missed = client.post(
                f"/api/chat/conversations/{conv_id}/messages", headers=h1, json={"body": "@copilot switch to train"},
            ).json()
            assert missed["plan_action"] is None and "would miss" in missed["agent_message"]["body"]
            for leg in client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()["active_itinerary"]["legs"]:
                if leg["slot_id"]:
                    assert client.delete(f"/api/itineraries/legs/{leg['leg_id']}", headers=h1).status_code in (200, 204)

            # 5) Transport change on PROPOSED itinerary creates CONFIRM card (never silent edit)
            client.post(f"/api/chat/conversations/{conv_id}/plan/propose", headers=h1)
            prop_swap = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot switch to train"},
            )
            assert prop_swap.status_code == 201
            swap_pa = prop_swap.json()["plan_action"]
            assert swap_pa is not None
            assert swap_pa["action_type"] == "CHANGE_TRANSPORT"
            assert swap_pa["status"] == "PENDING_CONFIRMATION"
            # Apply it and verify the travel legs changed
            swap_ok = client.post(
                f"/api/chat/plan-actions/{swap_pa['action_id']}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert swap_ok.status_code == 200
            snap_after_swap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            assert any(l["kind"] == "TRANSFER" for l in snap_after_swap["active_itinerary"]["legs"])

            # 6) CONFIRMED itinerary blocks direct leg edits/deletes (409)
            prop_id = snap_after_swap["active_proposal"]["proposal_id"]
            client.post(f"/api/chat/conversations/{conv_id}/plan/vote", headers=h1, json={"proposal_id": prop_id, "choice": "APPROVE"})
            client.post(f"/api/chat/conversations/{conv_id}/plan/vote", headers=h2, json={"proposal_id": prop_id, "choice": "APPROVE"})
            client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1)
            with psycopg.connect(settings.database_url) as conn:
                conn.execute("UPDATE itinerary SET status = 'CONFIRMED' WHERE itinerary_id = %s", (itin_id,))
                conn.commit()
            target_leg_id = snap_after_swap["active_itinerary"]["legs"][0]["leg_id"]
            assert client.patch(f"/api/itineraries/legs/{target_leg_id}", headers=h1, json={"title": "Tampered"}).status_code == 409
            assert client.delete(f"/api/itineraries/legs/{target_leg_id}", headers=h1).status_code == 409
    finally:
        _cleanup(created_trips, created_convs)


def test_standalone_group_chat_delhi_plan_date_budget_and_cost():
    """+New standalone GROUP chats auto-link a Trip on planning prompts and handle Delhi, dates, budget, and cost."""
    created_trips: list[int] = []
    created_convs: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            h1 = _headers(u1["token"])

            # Create a standalone GROUP chat (trip_id = None, matching '+ New' in Chat Hub)
            conv_res = client.post(
                "/api/chat/conversations",
                headers=h1,
                json={"kind": "GROUP", "title": "Pytest TEST GROUP", "agent_enabled": True, "agent_mode": "ACTIVE"},
            )
            assert conv_res.status_code == 201, conv_res.text
            conv = conv_res.json()["conversation"]
            assert conv["trip_id"] is None
            conv_id = conv["conversation_id"]
            created_convs.append(conv_id)

            # 1) Ask @copilot to make a plan to Delhi inside the standalone group
            m1 = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot MAKE A PLAN TO DELHI"},
            )
            assert m1.status_code == 201, m1.text
            d1 = m1.json()
            assert d1["agent_message"] is not None
            trip_id = d1["agent_message"]["agent_metadata_json"]["trip_id"]
            assert trip_id is not None
            created_trips.append(int(trip_id))
            assert "Delhi" in d1["agent_message"]["body"]
            trip_chat = client.get(f"/api/chat/trip/{trip_id}", headers=h1)
            assert trip_chat.status_code == 200, trip_chat.text
            assert trip_chat.json()["conversation_id"] == conv_id
            chats = client.get("/api/chat/conversations", headers=h1).json()["conversations"]
            assert [chat["conversation_id"] for chat in chats if chat["trip_id"] == trip_id] == [conv_id]

            # 2) Follow-up without @copilot: "VIA PLANE , ONLY 1 MEMBER IN GROUP"
            m2 = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "VIA PLANE , ONLY 1 MEMBER IN GROUP"},
            )
            assert m2.status_code == 201
            d2 = m2.json()
            assert d2["agent_message"] is not None
            assert "Flight" in d2["agent_message"]["body"]

            # 3) New date and budget together: the plan is redone for them
            later = START + timedelta(days=7)
            m3 = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot {later.day}TH {later:%B %Y}, BUDGET IS 50000".upper()},
            )
            assert m3.status_code == 201
            d3 = m3.json()
            assert d3["agent_message"] is not None
            window = client.get(f"/api/trips/{trip_id}", headers=h1).json()["trip"]
            assert window["start_date"] == str(later)
            assert "50,000" in d3["agent_message"]["body"]
            assert "Within Budget" in d3["agent_message"]["body"]

            # 4) Plan cost check returns real Delhi plan cost vs budget
            m4 = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot plan status PLAN COST"},
            )
            assert m4.status_code == 201
            d4 = m4.json()
            assert d4["agent_message"] is not None
            assert "Est. Total: INR" in d4["agent_message"]["body"]
            assert "Budget: INR 50,000" in d4["agent_message"]["body"]
            assert "Not Started" not in d4["agent_message"]["body"]
    finally:
        _cleanup(created_trips, created_convs)


def test_payment_chat_repair_keeps_the_group_when_trip_chat_was_created_first():
    trip_ids: list[int] = []
    try:
        with TestClient(app) as client:
            organizer = _login(client, "dilraj@yatra.local")
            member = _login(client, "arya@yatra.local")
            h1, h2 = _headers(organizer["token"]), _headers(member["token"])
            title = "Existing trip with a payment-only companion"
            trip_id, companion_id = _create_two_member_trip(client, h1, member, title)
            trip_ids.append(trip_id)
            result = client.post(
                "/api/chat/conversations",
                headers=h1,
                json={"kind": "GROUP", "title": title, "trip_id": trip_id, "member_ids": [member["user"]["user_id"]]},
            )
            assert result.status_code == 201, result.text
            assert result.json()["conversation"]["conversation_id"] == companion_id

            with psycopg.connect(settings.database_url) as conn:
                original_id = conn.execute(
                    "INSERT INTO chat_conversation (trip_id, kind, title, created_by) "
                    "VALUES (%s, 'GROUP', %s, %s) RETURNING conversation_id",
                    (trip_id, title, organizer["user"]["user_id"]),
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO chat_member (conversation_id, user_id, role) "
                    "SELECT %s, user_id, role FROM chat_member WHERE conversation_id = %s",
                    (original_id, companion_id),
                )
                conn.execute(
                    "INSERT INTO chat_message (conversation_id, sender_name, sender_type, message_type, body, agent_metadata_json) "
                    "VALUES (%s, 'Yatra Copilot', 'AGENT', 'PLAN_SUMMARY', 'Share paid', "
                    "jsonb_build_object('classification', 'PAYMENT_CONFIRMED'))",
                    (companion_id,),
                )
                conn.execute(
                    "INSERT INTO chat_message (conversation_id, sender_id, sender_name, sender_type, message_type, body) "
                    "VALUES (%s, %s, 'Dilraj', 'USER', 'TEXT', 'Our plans are here')",
                    (original_id, organizer["user"]["user_id"]),
                )
                migration = (_MIGRATIONS_DIR / "008_unify_trip_chat.sql").read_text(encoding="utf-8")
                conn.execute(migration)
                conn.execute(migration)

            for headers in (h1, h2):
                conv = client.get(f"/api/chat/trip/{trip_id}", headers=headers).json()
                assert conv["conversation_id"] == original_id
                result = client.get(f"/api/chat/conversations/{original_id}/messages", headers=headers)
                assert result.status_code == 200, result.text
                assert {msg["body"] for msg in result.json()["messages"]} == {"Our plans are here", "Share paid"}
                chats = client.get("/api/chat/conversations", headers=headers).json()["conversations"]
                assert [chat["conversation_id"] for chat in chats if chat["trip_id"] == trip_id] == [original_id]
    finally:
        _cleanup(trip_ids, [])


def test_planner_add_request_extends_the_latest_plan():
    """'Add a cafe' keeps the existing plan and appends the cafe, as a new draft version."""
    created_trips: list[int] = []
    try:
        with TestClient(app) as client:
            u1 = _login(client, "dilraj@yatra.local")
            u2 = _login(client, "arya@yatra.local")
            h1 = _headers(u1["token"])
            trip_id, _ = _create_two_member_trip(client, h1, u2, "Pytest Hampi Cafe")
            created_trips.append(trip_id)

            def draft(prompt: str) -> list[dict]:
                res = client.post("/api/itineraries/ai-draft", headers=h1, json={"trip_id": trip_id, "prompt": prompt})
                assert res.status_code == 201, res.text
                return res.json()["legs"]

            before = draft("plan a trip to Hampi by train")
            after = draft("Add a cafe")

            assert sorted(leg["title"] for leg in after) == sorted([leg["title"] for leg in before] + ["Cafe in Hampi"])
            assert [leg["span_start"] for leg in after] == sorted(leg["span_start"] for leg in after)
            assert next(leg for leg in after if leg["title"] == "Cafe in Hampi")["kind"] == "ACTIVITY"
            window = client.get(f"/api/trips/{trip_id}", headers=h1).json()
            day = START + timedelta(days=2)
            again = draft(f"add dinner by the river on {day.day} {day:%B %Y}")
            dinner = next(leg for leg in again if leg["title"] == "Dinner by the river in Hampi")
            assert str(dinner["span_start"]).startswith(str(day))

            # A date outside the trip is refused, and the trip itself is left alone
            outside = client.post("/api/itineraries/ai-draft", headers=h1, json={
                "trip_id": trip_id, "prompt": f"add dinner on {END + timedelta(days=30):%d %B %Y}",
            })
            assert outside.status_code == 400, outside.text
            assert client.get(f"/api/trips/{trip_id}", headers=h1).json() == window
    finally:
        _cleanup(created_trips, [])


def test_make_it_cheaper_revises_the_plan_and_its_hotel():
    trip_ids: list[int] = []
    with TestClient(app) as client:
        h1 = _headers(_login(client, "dilraj@yatra.local")["token"])
        arya = _login(client, "arya@yatra.local")
        trip_id, conv_id = _create_two_member_trip(client, h1, arya, "Agra on a budget")
        trip_ids.append(trip_id)
        try:
            def ask(body: str, headers: dict[str, str]) -> dict:
                res = client.post(f"/api/chat/conversations/{conv_id}/messages", headers=headers, json={"body": body})
                assert res.status_code == 201, res.text
                snap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
                return snap["active_itinerary"]

            def hotel(plan: dict) -> float:
                return sum(float(l["est_cost_inr"]) for l in plan["legs"] if l["kind"] == "HOTEL")

            first = ask("@copilot plan a 4 day Agra trip", h1)
            # Any member may ask for another draft, not just the organizer
            second = ask("@copilot make it cheaper", _headers(arya["token"]))
            assert second["itinerary_id"] != first["itinerary_id"]
            assert 0 < hotel(second) < hotel(first)
        finally:
            _cleanup(trip_ids, [conv_id])
