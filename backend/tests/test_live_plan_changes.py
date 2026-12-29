"""Changing a saved plan: real fares in place of estimates, and stops that clash. Needs a database."""
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.core.timeutil import IST, at_ist
from app.main import app
from app.repositories import itinerary_repo
from app.services import ai_planner, llm

SOON = date.today() + timedelta(days=20)
LATER = SOON + timedelta(days=2)


@pytest.fixture(scope="module")
def client():
    with TestClient(app, headers={"Authorization": f"Bearer {create_access_token(1, 'dilraj@yatra.local', 'Dilraj Singh')}"}) as c:
        yield c


def test_a_real_flight_and_stay_replace_the_estimates_and_the_plan_moves_around_them(client, monkeypatch):
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: (None, "rules"))
    end = SOON + timedelta(days=3)
    trip = client.post("/api/trips", json={
        "title": "Goa real fares", "start_date": str(SOON), "end_date": str(end), "quorum_pct": 60,
        "organizer_budget_ceiling": 40000, "organizer_joining_city": "Bengaluru",
    }).json()["trip_id"]
    draft = client.post("/api/itineraries/ai-draft", json={"trip_id": trip, "prompt": "Plan a trip to Goa by flight"}).json()
    plan = draft["itinerary"]["itinerary_id"]

    def legs():
        return client.get(f"/api/itineraries/trip/{trip}/snapshot").json()["active_itinerary"]["legs"]

    def add(kind, title, start, hours, cost, meta):
        return client.post(f"/api/itineraries/{plan}/legs", json={
            "kind": kind, "title": title, "span_start": start.isoformat(), "span_end": (start + timedelta(hours=hours)).isoformat(),
            "est_cost_inr": cost, "participant_ids": [1], "supplier_meta": {"destination": "Goa", **meta}, "replace_estimate": True,
        })

    # A late dinner the night before the flight home must survive a change of that flight.
    late = add("ACTIVITY", "Late dinner", at_ist(end - timedelta(days=1), ai_planner.time(21, 45)), 1, 0, {})
    assert late.status_code == 201, late.text
    before = len(legs())
    out = add("FLIGHT", "IndiGo 6E 1, Bengaluru to Goa", at_ist(SOON, ai_planner.time(14)), 1.5, 5200, {"role": "outbound", "price_source": "live_fare"})
    home = add("FLIGHT", "IndiGo 6E 2, Goa to Bengaluru", at_ist(end, ai_planner.time(9)), 1.5, 5400, {"role": "return", "price_source": "live_fare"})
    stay = add("HOTEL", "Stay at Sea View", at_ist(SOON, ai_planner.time(14)), 1, 9000, {"rooms": 1, "nights": 3, "price_source": "live_rate"})
    assert [out.status_code, home.status_code, stay.status_code] == [201, 201, 201], (out.text, home.text, stay.text)
    now = legs()
    assert "Late dinner" in [l["title"] for l in now]
    assert [l["title"] for l in now if l["kind"] in ("FLIGHT", "TRANSFER")] == ["IndiGo 6E 1, Bengaluru to Goa", "IndiGo 6E 2, Goa to Bengaluru"]
    assert [l["title"] for l in now if l["kind"] == "HOTEL"] == ["Stay at Sea View"]
    assert len(now) + len(out.json()["dropped"]) + len(home.json()["dropped"]) == before
    arrives = datetime.fromisoformat(now[0]["span_end"])
    assert now[0]["kind"] == "FLIGHT" and all(datetime.fromisoformat(l["span_start"]) > arrives for l in now[1:])
    assert now[-1]["title"].startswith("IndiGo 6E 2") and datetime.fromisoformat(now[-1]["span_start"]).astimezone(IST).hour == 9


def test_adding_a_stop_at_a_busy_time_moves_it_and_says_so(client, monkeypatch):
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: (None, "rules"))
    trip = client.post("/api/trips", json={
        "title": "Goa busy time", "start_date": str(SOON), "end_date": str(LATER), "quorum_pct": 60,
        "organizer_budget_ceiling": 40000, "organizer_joining_city": "Goa",
    }).json()["trip_id"]
    plan = client.post("/api/itineraries", json={"trip_id": trip, "summary": "Beach days"}).json()["itinerary_id"]
    day2 = SOON + timedelta(days=1)
    client.post(f"/api/itineraries/{plan}/legs", json={
        "kind": "ACTIVITY", "title": "Fort walk", "span_start": at_ist(day2, ai_planner.time(8)).isoformat(),
        "span_end": at_ist(day2, ai_planner.time(10)).isoformat(), "participant_ids": [1], "supplier_meta": {"destination": "Goa"},
    })
    ctx = ai_planner.load_context(trip)
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: ({
        "title": "Dolphin watching", "kind": "ACTIVITY", "date": None, "start_time": "08:00", "duration_minutes": 60, "cost_per_person_inr": 900, "slot_id": None,
    }, "test"))
    found = ai_planner.resolve_addition(ctx, ctx["current"]["legs"], "add dolphin watching on day 2 at 8am")
    assert found["start"].astimezone(IST).strftime("%H:%M") == "10:30" and "Fort walk" in found["moved"]
    # The single-plan lookup carries the same times and people as the list, so a clash found later can be worked around too.
    leg = itinerary_repo.get_itinerary(plan)["legs"][0]
    assert leg["span_start"] < leg["span_end"] and leg["participants"]


def test_paying_someone_back_settles_the_debt_without_adding_to_spending(client):
    trip = client.post("/api/trips", json={
        "title": "Cash back", "start_date": str(SOON), "end_date": str(LATER), "quorum_pct": 60,
        "organizer_budget_ceiling": 40000, "organizer_joining_city": "Goa",
    }).json()["trip_id"]
    assert client.post(f"/api/trips/{trip}/members", json={"user_id": 2, "role": "MEMBER", "budget_ceiling": 9000, "joining_city": "Goa"}).status_code == 201
    base = {"trip_id": trip, "rule": "EQUAL"}
    client.post("/api/expenses", json={**base, "payer_id": 2, "description": "Dinner", "amount": 1000})
    owed = client.get(f"/api/expenses/trip/{trip}").json()["settlements"]
    assert [(s["from_user_id"], s["to_user_id"], s["amount_inr"]) for s in owed] == [(1, 2, 500.0)]
    client.post("/api/expenses", json={**base, "payer_id": 1, "description": "Paid back Arya Wadhwa", "amount": 500, "rule": "EXACT", "exact_shares": {"2": 500}})
    assert client.get(f"/api/expenses/trip/{trip}").json()["settlements"] == []
    group = next(g for g in client.get("/api/trips/grouped-overview").json() if g["trip_id"] == trip)
    assert float(group["expense_total_inr"]) == 1000
