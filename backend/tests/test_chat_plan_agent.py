from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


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
            "start_date": "2027-06-10",
            "end_date": "2027-06-13",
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

            trip_id, conv_id = _create_two_member_trip(client, h1, u2, "Pytest Hampi Rail Plan")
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

            # 1) Draft full plan via chat with train transport (non-flight)
            draft_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot plan a 3-day Hampi trip by train under 15000"},
            )
            assert draft_msg.status_code == 201, draft_msg.text
            agent_body = draft_msg.json()["agent_message"]["body"]
            assert "**Plan v" in agent_body
            assert "Train" in agent_body or "TRANSFER" in agent_body
            assert len(agent_body.splitlines()) <= 7

            snap1 = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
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
            assert "FLIGHT" in followup_plane.json()["agent_message"]["body"]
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
            assert winner["hold"] is not None
            assert winner["hold"]["state"] == "HELD"

            # 3) Reschedule the added leg via chat proposal & confirm
            resched_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": f"@copilot move leg #{leg_id} to 4 pm"},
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

            # 5) Group acceptance: ALL members in group must accept to proceed
            prop_res = client.post(f"/api/chat/conversations/{conv_id}/plan/propose", headers=h1)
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
            assert v1.json()["readiness"]["all_members_accepted"] is False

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
            assert v2_rej.json()["readiness"]["all_members_accepted"] is False
            assert client.post(f"/api/chat/conversations/{conv_id}/plan/finalize", headers=h1).status_code == 409

            # Second member switches to APPROVE -> 2/2 accepted -> finalize succeeds
            v2 = client.post(
                f"/api/chat/conversations/{conv_id}/plan/vote",
                headers=h2,
                json={"proposal_id": proposal_id, "choice": "APPROVE"},
            )
            assert v2.status_code == 200
            assert v2.json()["agent_message"] is not None
            assert v2.json()["readiness"]["all_members_accepted"] is True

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
                json={"body": "@copilot plan a Hampi trip by bus"},
            )
            assert d_res.status_code == 201
            snap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            itin_id = snap["active_itinerary"]["itinerary_id"]
            existing_leg = snap["active_itinerary"]["legs"][0]

            # 1) Non-member (Aarush) blocked from listing or responding to plan actions (403)
            assert client.get(f"/api/chat/conversations/{conv_id}/plan-actions", headers=h3).status_code == 403

            # 2) Regular MEMBER (Arya) cannot confirm Dilraj's ADD_SPOT proposal (403)
            spot_res = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot add Taj Mahal Night Viewing to plan"},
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
            taj_slot = next(s for s in slots_before if "Taj Mahal" in s["poi_name"])
            taken_before = int(taj_slot["seats_taken"])

            # Oversell (999 seats) rejected by PostgreSQL chk_capacity_no_oversell (23514 -> 409)
            over_msg = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot hold 999 tickets for Taj Mahal Night Viewing"},
            )
            assert over_msg.status_code == 201
            over_aid = over_msg.json()["plan_action"]["action_id"]
            over_resp = client.post(
                f"/api/chat/plan-actions/{over_aid}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert over_resp.status_code == 409
            # Action resets cleanly to PENDING_CONFIRMATION on failure
            actions_after_fail = client.get(f"/api/chat/conversations/{conv_id}/plan-actions", headers=h1).json()["plan_actions"]
            assert any(a["action_id"] == over_aid and a["status"] == "PENDING_CONFIRMATION" for a in actions_after_fail)

            # Valid hold (2 seats) + real-time WS broadcast check
            with client.websocket_connect("/api/chat/live", subprotocols=["yatra.chat", f"bearer.{u2['token']}"]) as sock2:
                init_evt = sock2.receive_json()
                assert init_evt["event"] == "connected"

                hold_msg = client.post(
                    f"/api/chat/conversations/{conv_id}/messages",
                    headers=h1,
                    json={"body": "@copilot hold 2 tickets for Taj Mahal Night Viewing"},
                )
                assert hold_msg.status_code == 201
                hold_aid = hold_msg.json()["plan_action"]["action_id"]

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
            taj_after_hold = next(s for s in slots_after_hold if int(s["slot_id"]) == int(taj_slot["slot_id"]))
            assert int(taj_after_hold["seats_taken"]) == taken_before + 2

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
            taj_after_rel = next(s for s in slots_after_rel if int(s["slot_id"]) == int(taj_slot["slot_id"]))
            assert int(taj_after_rel["seats_taken"]) == taken_before

            # 5) Transport change on PROPOSED itinerary creates CONFIRM card (never silent edit)
            client.post(f"/api/chat/conversations/{conv_id}/plan/propose", headers=h1)
            prop_swap = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot switch to flight"},
            )
            assert prop_swap.status_code == 201
            swap_pa = prop_swap.json()["plan_action"]
            assert swap_pa is not None
            assert swap_pa["action_type"] == "CHANGE_TRANSPORT"
            assert swap_pa["status"] == "PENDING_CONFIRMATION"
            # Apply it and verify leg updated to FLIGHT
            swap_ok = client.post(
                f"/api/chat/plan-actions/{swap_pa['action_id']}/respond",
                headers=h1,
                json={"action": "CONFIRM"},
            )
            assert swap_ok.status_code == 200
            snap_after_swap = client.get(f"/api/itineraries/trip/{trip_id}/snapshot", headers=h1).json()
            assert any(l["kind"] == "FLIGHT" for l in snap_after_swap["active_itinerary"]["legs"])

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

            # 3) Date + Budget update (with 'DECEMEBER' typo): updates preferences instead of canned Budget Check
            m3 = client.post(
                f"/api/chat/conversations/{conv_id}/messages",
                headers=h1,
                json={"body": "@copilot 12TH DECEMEBER 2026, BUDGET IS 50000"},
            )
            assert m3.status_code == 201
            d3 = m3.json()
            assert d3["agent_message"] is not None
            assert "12 Dec 2026" in d3["agent_message"]["body"]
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
