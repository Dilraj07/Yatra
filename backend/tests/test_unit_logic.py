from datetime import date, timedelta

import httpx
from fastapi import HTTPException
import pytest

from app.core.config import settings
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.services import ai_planner, chat_plan_agent, places
from app.services.expense_service import compute_settlements


def test_dev_bypass_blocked_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    with pytest.raises(HTTPException) as exc:
        decode_access_token("demo_token")
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException) as exc_clerk:
        decode_access_token("clerk_tok_fake123")
    assert exc_clerk.value.status_code == 401


def test_password_hashing_and_verification():
    pw_hash = hash_password("secure_pass_2026")
    assert verify_password("secure_pass_2026", pw_hash) is True
    assert verify_password("wrong_password", pw_hash) is False


def test_jwt_roundtrip():
    token = create_access_token(42, "dilraj@yatra.local", "Dilraj Singh")
    payload = decode_access_token(token)
    assert payload["sub"] == 42
    assert payload["email"] == "dilraj@yatra.local"


def test_greedy_settlement_balances_to_zero():
    balances = [
        {"user_id": 1, "full_name": "Dilraj", "net_balance_inr": 2000.00},
        {"user_id": 2, "full_name": "Arya", "net_balance_inr": -1200.00},
        {"user_id": 3, "full_name": "Aarush", "net_balance_inr": -800.00},
    ]
    transfers = compute_settlements(balances)
    assert len(transfers) == 2
    assert sum(t["amount_inr"] for t in transfers) == 2000.00
    assert all(t["to_name"] == "Dilraj" for t in transfers)


def test_production_sandbox_fallback_fail_closed(monkeypatch):
    from app.core.exceptions import UnauthorizedError
    from app.schemas.auth import ClerkSyncRequest
    from app.services import auth_service, payment_service

    monkeypatch.setattr(settings, "allow_sandbox_fallback", False)
    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    monkeypatch.setattr(settings, "clerk_secret_key", "")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")

    assert payment_service.verify_razorpay_webhook_signature(b"{}", "anything") is False

    with pytest.raises(UnauthorizedError):
        auth_service.sync_clerk_user(
            ClerkSyncRequest(email="user@example.com", full_name="Test", clerk_id="user_1")
        )


def test_trips_mutations_reject_bogus_bearer_token(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    monkeypatch.setattr(settings, "dev_auth_bypass", False)
    client = TestClient(app)
    res = client.post(
        "/api/trips/1/members",
        headers={"Authorization": "Bearer not_a_real_jwt"},
        json={"user_id": 2, "role": "MEMBER", "budget_ceiling": 10000, "joining_city": "Delhi"},
    )
    assert res.status_code == 401


def test_health_ready_probe(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main_mod

    with TestClient(main_mod.app) as client:
        ok = client.get("/api/health/ready")
        assert ok.status_code == 200
        assert ok.json()["postgres"] is True

        monkeypatch.setattr(main_mod, "_draining", True)
        draining = client.get("/api/health/ready")
        assert draining.status_code == 503
        assert draining.json()["status"] == "draining"


def test_placeholder_keys_stripped():
    from app.core.config import Settings

    s = Settings(_env_file=None, OPEN_AI_API="sk-proj-placeholder", clerk_secret_key="pk_test_placeholder")
    assert s.openai_api_key == ""
    assert s.clerk_secret_key == ""


def test_radar_hotel_prices_unconfigured(monkeypatch):
    from fastapi.testclient import TestClient
    import app.routers.radar as radar_mod
    from app.main import app

    monkeypatch.setattr(radar_mod.settings, "serpapi_api_key", "")
    radar_mod._CACHE.clear()
    start = date.today() + timedelta(days=20)
    url = f"/api/radar/hotel-prices?city=Goa&check_in_date={start}&check_out_date={start + timedelta(days=2)}"
    assert TestClient(app).get(url).status_code == 401
    token = create_access_token(1, "dilraj@yatra.local", "Dilraj Singh")
    res = TestClient(app).get(url, headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    body = res.json()
    assert body["configured"] is False
    assert body["hotels"] == []


def _context(*cities: str, constraints: tuple = (), current: dict | None = None) -> dict:
    """What the planner knows about a trip, without a database."""
    start = date.today() + timedelta(days=30)
    return {
        "trip": {"trip_id": 1, "organizer_id": 1, "title": "Friends trip", "start_date": start, "end_date": start + timedelta(days=3)},
        "members": [{"user_id": i, "full_name": f"Member {i}", "joining_city": c} for i, c in enumerate(cities, 1)],
        "constraints": list(constraints), "budget_inr": None, "current": current,
    }


@pytest.mark.parametrize("mode,kind", [("FLIGHT", "FLIGHT"), ("TRAIN", "TRANSFER"), ("BUS", "TRANSFER"), ("CAR", "TRANSFER")])
def test_everyone_travels_from_their_own_city(mode, kind):
    ctx = _context("Bengaluru", "Bengaluru", "Delhi", "Jaipur")
    legs = ai_planner.build_transport_legs(ctx, "Jaipur", mode, ctx["trip"]["start_date"], ctx["trip"]["end_date"])
    outbound = {l["title"].split(" from ")[1]: l["user_ids"] for l in legs if l["supplier_meta"]["role"] == "outbound"}
    assert outbound == {"Bengaluru to Jaipur": [1, 2], "Delhi to Jaipur": [3]}  # the local member does not travel
    assert len(legs) == 4 and all(l["kind"] == kind for l in legs)


@pytest.mark.parametrize(
    "prompt,expected",
    [
        ("plan a trip from Bengaluru to Mysore", "Mysuru"),
        ("plan a trip from Bangalore to Jaipur", "Jaipur"),
        ("plan a trip from Mumbai to Coorg", "Coorg"),
        ("plan a trip to Bengaluru", "Bengaluru"),
    ],
)
def test_origin_is_not_mistaken_for_destination(prompt, expected):
    assert ai_planner.extract_destination(prompt) == expected


def test_empty_openai_alias_does_not_hide_the_other_key(monkeypatch):
    # docker-compose passes unset variables through as empty strings
    monkeypatch.setenv("OPEN_AI_API", "")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-value")
    assert type(settings)(_env_file=None).openai_api_key == "sk-test-value"


def test_changing_a_goa_plan_stays_in_goa(monkeypatch):
    # The model copies the city from the trip's name; a request that names no city must not move the plan.
    current = {"legs": [{"supplier_meta": {"destination": "Goa"}}], "summary": "Goa"}
    ctx = _context("Bengaluru", current=current)
    ctx["trip"]["title"] = "Agra weekend"
    assert ai_planner.plan_destination(current) == "Goa"
    assert ai_planner.trip_destination(ctx["trip"], current) == "Goa"
    answer = {
        "kind": "REVISE", "destination": "Agra", "transport_mode": None, "start_date": None, "days": None,
        "include_hotel": True, "budget_inr": None, "budget_scope": None,
    }
    monkeypatch.setattr(ai_planner.llm, "complete_json", lambda *_, **__: (dict(answer), "fake"))
    req, _ = ai_planner.understand_request("make it cheaper", ctx)
    assert req["kind"] == "REVISE" and req["destination"] is None
    # Naming a new city starts a fresh plan, so nothing from Goa is carried over.
    req, _ = ai_planner.understand_request("take us to Agra instead", ctx)
    assert req["kind"] == "NEW" and req["destination"] == "Agra"


def test_model_cannot_invent_places_times_or_tickets():
    ctx = _context("Bengaluru", "Delhi")
    day = ctx["trip"]["start_date"]
    windows = [(ai_planner.at_ist(day, ai_planner.DAY_OPENS), ai_planner.at_ist(day, ai_planner.DAY_CLOSES))]

    def activity(title: str, start: str = "10:00", slot_id: int | None = None) -> dict:
        return {"title": title, "date": str(day), "start_time": start, "duration_minutes": 90, "kind": "ACTIVITY",
                "slot_id": slot_id, "cost_per_person_inr": 100, "why": ""}

    trace: list[dict] = []
    legs = ai_planner._check_activities(
        {"activities": [activity("Mehtab Bagh"), activity("Mehtab Bagh", "14:00"), activity("Hawa Mahal, Jaipur", "16:00"),
                        activity("Late show", "23:30"), activity("Kinari Bazaar", "17:00", slot_id=999)]},
        ctx, "Agra", windows, [], trace,
    )
    assert sorted(l["title"] for l in legs) == ["Kinari Bazaar", "Mehtab Bagh"]
    assert all(l.get("slot_id") is None for l in legs)
    assert {t["title"] for t in trace if t["status"] == "refused"} == {"Hawa Mahal, Jaipur", "Late show", "Kinari Bazaar"}


def test_plan_without_a_model_never_repeats_a_place():
    ctx = _context("Bengaluru")
    windows = ai_planner._day_windows(
        ctx["trip"]["start_date"], ctx["trip"]["end_date"], ai_planner.at_ist(ctx["trip"]["start_date"], ai_planner.DAY_OPENS), True,
    )
    for city in places.DESTINATIONS.values():
        titles = [l["title"] for l in ai_planner._rules_activities(ctx, city["name"], windows, [])]
        assert len(titles) >= 4 and len(set(titles)) == len(titles), city["name"]


def test_late_arrival_still_gets_a_room_that_night():
    ctx = _context("Bengaluru", "Delhi")
    first, last = ctx["trip"]["start_date"], ctx["trip"]["end_date"]
    arrival = ai_planner.at_ist(first + timedelta(days=1), ai_planner.time(20, 30))
    hotel = ai_planner._hotel_leg(ctx, "Jaipur", arrival, last, "", 2500, "typical_rate")
    assert hotel["supplier_meta"]["nights"] == 2
    assert hotel["start"] > arrival


@pytest.mark.parametrize(
    "text,route",
    [
        ("@copilot we want to visit the coffee estates of Chikmagalur, driving", "DRAFT_PLAN"),
        ("@copilot add Virupaksha temple", "ADD_SPOT"),
    ],
)
def test_requests_are_understood_without_a_model(text, route):
    assert chat_plan_agent._route_by_rules(text) == route


def test_filler_words_do_not_match_unrelated_places():
    pois = [{"poi_id": 1, "name": "Virupaksha Temple", "city": "Hampi"}, {"poi_id": 2, "name": "Agra Fort Diwan-i-Khas Circuit", "city": "Agra"}]
    assert chat_plan_agent._match_poi("we want to visit the coffee estates of Chikmagalur, driving", pois) is None
    assert chat_plan_agent._match_poi("add the Virupaksha temple", pois)["poi_id"] == 1


@pytest.mark.parametrize(
    "prompt,expects_hotel",
    [
        ("we want to visit the coffee estates of Chikmagalur, driving", True),
        ("plan a day trip to Mysore", False),
        ("plan a day-trip to Mysore", False),
        ("plan a trip to Mysore, no hotel", False),
        ("plan a 3 day trip to Mysore", True),
    ],
)
def test_plan_has_hotel_unless_user_opts_out(prompt, expects_hotel):
    assert ai_planner._wants_hotel(prompt) is expects_hotel


@pytest.mark.parametrize("prompt,scope", [
    ("4 day Agra trip, under 60000", "GROUP"),
    ("4 day Agra trip, under 60000 for all of us", "GROUP"),
    ("4 day Agra trip, 20000 per person", "PER_PERSON"),
    ("4 day Agra trip, 20000 each", "PER_PERSON"),
])
def test_budget_is_per_person_only_when_said(monkeypatch, prompt, scope):
    guess = {
        "kind": "NEW", "destination": "Agra", "transport_mode": None, "start_date": None, "days": 4, "include_hotel": True,
        "budget_inr": 20000 if "20000" in prompt else 60000, "budget_scope": "GROUP" if scope == "PER_PERSON" else "PER_PERSON",
    }
    monkeypatch.setattr(ai_planner.llm, "complete_json", lambda *_, **__: (dict(guess), "fake"))
    assert ai_planner.understand_request(prompt, _context("Bengaluru"))[0]["budget_scope"] == scope


def test_popular_region_names_look_up_their_main_town(monkeypatch):
    asked = []

    class Client:
        def __init__(self, *_, **__): pass
        def __enter__(self): return self
        def __exit__(self, *_): return False

        def get(self, _url, params):
            asked.append(params["name"])
            return httpx.Response(200, json={"results": [{"name": "Madikeri", "latitude": 12.42, "longitude": 75.73}]})

    monkeypatch.setattr(places.httpx, "Client", Client)
    monkeypatch.setattr(places, "_GEOCODED", {})
    assert places.resolve_destination("Coorg")["name"] == "Coorg"
    assert asked == ["Madikeri"]


@pytest.mark.parametrize("text,offset", [
    ("move dinner to 8pm", None), ("move dinner to 20:30", None), ("add yoga on day 2 at 7am", 1),
    ("dinner on the last evening", 3), ("a walk on the first morning", 0),
])
def test_a_time_is_never_read_as_a_day(text, offset):
    start = date.today() + timedelta(days=30)
    assert ai_planner.day_of_trip(text, start, start + timedelta(days=3)) == (None if offset is None else start + timedelta(days=offset))


def test_named_wishes_go_on_the_day_and_time_asked():
    ctx = _context("Bengaluru")
    first, last = ctx["trip"]["start_date"], ctx["trip"]["end_date"]
    leaves = ai_planner.at_ist(last, ai_planner.RETURN_DEPARTS)
    windows = ai_planner._day_windows(first, last, ai_planner.at_ist(first, ai_planner.time(9)), True, leaves)
    wish = {"kind": "ACTIVITY", "duration_minutes": 120, "cost_per_person_inr": 2000}
    notes: list = []
    legs = ai_planner._wish_legs(ctx, [
        {**wish, "title": "Dinner at Thalassa", "day": -1, "start_time": "19:30"},
        {**wish, "title": "Scuba diving", "day": 2, "start_time": "09:00"},
    ], "Goa", first, last, windows, [], [], notes)
    when = {l["title"]: l["start"] for l in legs}
    assert when["Scuba diving"] == ai_planner.at_ist(first + timedelta(days=1), ai_planner.time(9))
    # Everyone flies home on the last afternoon, so the last evening is the one before.
    assert when["Dinner at Thalassa"] == ai_planner.at_ist(last - timedelta(days=1), ai_planner.time(19, 30))
    assert "Your picks are in" in notes[0] and len(notes) == 1
    answer = {"activities": [
        {"title": "Thalassa Greek Restaurant", "date": str(first), "start_time": "19:00", "duration_minutes": 90, "kind": "ACTIVITY", "slot_id": None, "cost_per_person_inr": 900},
        {"title": "Fontainhas walk", "date": str(first), "start_time": "11:00", "duration_minutes": 90, "kind": "ACTIVITY", "slot_id": None, "cost_per_person_inr": 0},
    ]}
    kept = ai_planner._check_activities(answer, ctx, "Goa", ai_planner._without(windows, legs), [], [], legs)
    assert [l["title"] for l in kept] == ["Fontainhas walk"]


def test_rupees_ignore_an_exchange_rate():
    from app.schemas.expense import ExpenseCreate
    assert ExpenseCreate(trip_id=1, payer_id=1, description="Tea", amount=10, currency="INR", fx_to_inr=5).fx_to_inr == 1
