"""Turns a request into a dated, costed plan.

The model chooses (destination, activities, wording). This module supplies the facts (dates, who travels from
where, preferences, budget, real ticket slots), checks every answer against them, and lets PostgreSQL have the
last word: a leg the database rejects is moved and tried again, and each attempt is kept in the trace.
"""
import json
import logging
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import psycopg
from pymongo.errors import PyMongoError

from app.core.db import get_mongo_db, get_pg_conn
from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.core.timeutil import IST, at_ist, fmt_day, fmt_when, ist_today, parse_clock, parse_day
from app.repositories import itinerary_repo, trip_repo, voting_repo
from app.services import llm, places
from app.services.trip_service import MAX_TRIP_DAYS, check_trip_dates

logger = logging.getLogger("yatra.planner")

DEFAULT_ORIGIN = "Bengaluru"
MODES = ("FLIGHT", "TRAIN", "BUS", "CAR")
MODE_LABEL = {"FLIGHT": "Flight", "TRAIN": "Train", "BUS": "Bus", "CAR": "Car"}
TYPICAL_ROOM_NIGHT_INR = 2500.0
CHEAPEST_ROOM_NIGHT_INR = 1200
DAY_OPENS, DAY_CLOSES, RETURN_DEPARTS = time(8, 0), time(21, 30), time(17, 0)
MAX_ATTEMPTS = 8
PER_PERSON_WORDS = re.compile(r"\b(each|apiece|per (person|head|member|pax)|(a|/) ?(person|head)|pp)\b", re.I)
CHEAPER_WORDS = re.compile(r"\bcheap(er)?\b|\bless expensive\b|\bsave money\b|\b(lower|cut|reduce)\b.{0,20}\b(cost|price|budget)", re.I)

Window = tuple[datetime, datetime]


# ---------------------------------------------------------------------------
# Reading a request without a model
# ---------------------------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def parse_prompt_date(text: str) -> date | None:
    """The first calendar date in the text. Without a year it means the next time that day comes round."""
    lower = (text or "").lower()
    today = ist_today()
    iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", lower)
    found = [(int(iso[1]), int(iso[2]), int(iso[3]))] if iso else []
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{3,12})(?:,?\s+(20\d{2}))?\b", lower):
        if m[2][:3] in _MONTHS:
            found.append((int(m[3] or 0), _MONTHS[m[2][:3]], int(m[1])))
    for m in re.finditer(r"\b([a-z]{3,12})\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!:)(?:,?\s+(20\d{2}))?", lower):
        if m[1][:3] in _MONTHS and m[1] not in ("mark", "mayor", "marathon", "decide", "junction", "market"):
            found.append((int(m[3] or 0), _MONTHS[m[1][:3]], int(m[2])))
    for year, month, day in found:
        try:
            if year:
                return date(year, month, day)
            candidate = date(today.year, month, day)
            return candidate if candidate >= today else date(today.year + 1, month, day)
        except ValueError:
            continue
    return None


_BUDGET_WORDS = r"(?:budget|under|within|below|maximum|max|limit|ceiling|up\s?to|inr|rs\.?|₹)"
_AMOUNT = r"(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?)?\b"


def parse_prompt_budget(text: str) -> float | None:
    """An amount counts as a budget only when the text says so; other numbers are left alone."""
    lower = (text or "").lower()
    match = re.search(
        rf"{_BUDGET_WORDS}(?:\s+(?:is|of|to|for|around|about|the|trip|group|our|total|inr|rs\.?))*\s*[:=]?\s*₹?\s*{_AMOUNT}", lower
    ) or re.search(rf"\b{_AMOUNT}\s*(?:inr|rs|rupees|budget)\b", lower)
    if not match:
        return None
    value = float(match[1].replace(",", "")) * {"k": 1e3, "l": 1e5}.get((match[2] or " ")[0], 1)
    return round(value, 2) if value >= 500 else None


_DAY_TRIP = re.compile(r"(?<!\d )(?<!\d-)\bday[ -]trip\b")  # "a day trip", not "a 3 day trip"


def parse_prompt_days(text: str) -> int | None:
    lower = (text or "").lower()
    if _DAY_TRIP.search(lower):
        return 1
    match = re.search(r"\b(\d{1,2})[ -]?(day|night)s?\b", lower)
    if not match:
        return 2 if re.search(r"\bweekend\b", lower) else None
    days = int(match[1]) + (1 if match[2] == "night" else 0)
    return days if 1 <= days <= MAX_TRIP_DAYS else None


def day_of_trip(text: str, start: date, end: date) -> date | None:
    """The day a message names: a date, 'day 2', 'the last evening' or a weekday inside the trip. None if it names none."""
    exact = parse_prompt_date(text)
    if exact:
        return exact
    lower = text.lower()
    m = re.search(r"\bday\s+(\d{1,2})\b", lower) or re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\s+day\b", lower)
    if m and 1 <= int(m[1]) <= (end - start).days + 1:
        return start + timedelta(days=int(m[1]) - 1)
    for words, day in (("first", start), ("second", start + timedelta(days=1)), ("third", start + timedelta(days=2)), ("last|final", end)):
        if re.search(rf"\b(?:{words})\s+(?:day|morning|afternoon|evening|night)\b", lower) and day <= end:
            return day
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    return next((d for d in days if re.search(rf"\b(?:{d:%A}|{d:%a})\b", text, re.I)), None)


def extract_destination(prompt: str, fallback: str = "") -> str:
    lower = (prompt or "").lower()
    # "from X" names a starting point, never the destination.
    names = "|".join(re.escape(n) for n in [*places._ALIASES, *places.DESTINATIONS])
    lower = re.sub(rf"\bfrom\s+(?:{names})\b", " ", lower)
    known = places.find_known_city(lower)
    if known:
        return places.DESTINATIONS[known]["name"]
    starts = re.finditer(
        r"\b(?:plan|trip|itinerary|travel|fly|go|going|head|visit|holiday)\s+(?:to|for|in)?\s*(?:a\s+|the\s+)?(?=([a-z][a-z\s-]{1,28}))", lower
    )
    for match in starts:
        candidate = re.split(r"\b(?:by|via|with|under|within|budget|on|for|from|in|trip|and)\b", match[1])[0]
        filler = {"plan", "holiday", "vacation", "tour", "itinerary", "our", "day", "a", "to", "us", "next", "this", "weekend", "somewhere"}
        words = [w for w in candidate.split() if w not in filler]
        if words:
            return " ".join(w.title() for w in words[:3])
    return fallback


_MODE_WORDS = (
    ("FLIGHT", r"\b(?:plane|flights?|fly|flying|by air|airways)\b"),
    ("TRAIN", r"\b(?:trains?|rail|railway|vande bharat|shatabdi)\b"),
    ("BUS", r"\b(?:bus|buses|volvo|coach)\b"),
    ("CAR", r"\b(?:cars?|cab|taxi|drive|driving|road ?trip|suv|innova)\b"),
)


def infer_transport_mode(text: str) -> str | None:
    """The way of travelling the text asks for, NONE if the group arranges its own, None if it does not say."""
    lower = (text or "").lower()
    if re.search(r"\b(?:no|own) (?:transport|travel)\b", lower):
        return "NONE"
    return next((mode for mode, pattern in _MODE_WORDS if re.search(pattern, lower)), None)


def _wants_hotel(prompt: str) -> bool:
    """A stay is part of every plan unless the user opts out."""
    lower = (prompt or "").lower()
    return not re.search(r"\b(?:no hotel|without (?:a )?hotel)\b", lower) and not _DAY_TRIP.search(lower)


_ADD_REQUEST = re.compile(r"^\s*(?:@\w+\s+)?(?:please\s+)?(?:add|include)\s+(.+)$", re.IGNORECASE | re.DOTALL)


# ---------------------------------------------------------------------------
# Facts about the trip
# ---------------------------------------------------------------------------


def load_context(trip_id: int) -> dict[str, Any]:
    detail = trip_repo.get_trip_detail(trip_id)
    if not detail:
        raise NotFoundError(f"Trip {trip_id} not found")
    trip, members = detail["trip"], detail["members"]
    if trip["status"] == "CANCELLED":
        raise ConflictError("This trip was cancelled, so it can no longer be planned.")
    itineraries = itinerary_repo.list_trip_itineraries(trip_id)
    if any(i["status"] == "CONFIRMED" for i in itineraries):
        raise ConflictError("This trip is already booked. Cancel the booking before making a new plan.")
    ceilings = [float(m["budget_ceiling"]) for m in members if m["budget_ceiling"]]
    budget = float(trip["group_budget_inr"]) if trip["group_budget_inr"] else (
        min(ceilings) * len(members) if ceilings else None
    )
    return {
        "trip": trip, "members": members, "constraints": detail["constraints"], "budget_inr": budget,
        "current": next((i for i in itineraries if i["legs"]), None),
    }


def plan_destination(itinerary: dict[str, Any] | None) -> str | None:
    for leg in (itinerary or {}).get("legs") or []:
        dest = (leg.get("supplier_meta") or {}).get("destination")
        if dest and not dest.isupper():  # skip bare airport codes such as DEL
            return dest
    return None


def trip_destination(ctx_trip: dict[str, Any], itinerary: dict[str, Any] | None) -> str | None:
    known = places.find_known_city(ctx_trip["title"])
    return plan_destination(itinerary) or (places.DESTINATIONS[known]["name"] if known else None)


def list_window_slots(start: date, end: date, seats: int = 1) -> list[dict[str, Any]]:
    """Ticket slots the group could really use: in the future, inside the dates, with room."""
    with get_pg_conn() as conn:
        return conn.execute(
            "SELECT * FROM slot_availability WHERE window_start > NOW() AND window_start >= %s AND window_end <= %s "
            "AND seats_remaining >= %s ORDER BY window_start, slot_id",
            (at_ist(start, time.min), at_ist(end + timedelta(days=1), time.min), seats),
        ).fetchall()


def describe_preferences(ctx: dict[str, Any]) -> list[str]:
    lines = []
    for c in ctx["constraints"]:
        value = c["value"] if isinstance(c["value"], dict) else {"value": c["value"]}
        details = ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in value.items())
        lines.append(f"{c['full_name']} ({'must' if c['is_hard'] else 'would like'}) {c['kind'].lower()} - {details}")
    return lines


def _max_activities_per_day(ctx: dict[str, Any]) -> int:
    limits = [int(c["value"]["max_activities_per_day"]) for c in ctx["constraints"]
              if c["kind"] == "PACE" and str((c["value"] or {}).get("max_activities_per_day", "")).isdigit()]
    return max(1, min([*limits, 4]))


def _earliest_departure(ctx: dict[str, Any], user_ids: set[int]) -> time:
    times = [time(7, 0)]
    for c in ctx["constraints"]:
        if c["kind"] == "DEPARTURE_TIME" and int(c["user_id"]) in user_ids:
            found = re.search(r"\b(\d{1,2}:\d{2})", str((c["value"] or {}).get("earliest_departure") or ""))
            clock = parse_clock(found[1]) if found else None
            if clock:
                times.append(clock)
    return min(max(times), time(16, 0))


# ---------------------------------------------------------------------------
# Step 1: what is being asked for?
# ---------------------------------------------------------------------------

_REQUEST_SCHEMA = llm.obj(
    kind=llm.enum("NEW", "ADD", "REVISE"),
    destination=llm.nullable("string"),
    transport_mode=llm.enum(*MODES, "NONE", optional=True),
    start_date=llm.nullable("string"),
    days=llm.nullable("integer"),
    include_hotel={"type": "boolean"},
    budget_inr=llm.nullable("number"),
    budget_scope=llm.enum("GROUP", "PER_PERSON", optional=True),
    must_do={"type": "array", "items": llm.obj(
        title={"type": "string"}, kind=llm.enum("ATTRACTION", "ACTIVITY"), day=llm.nullable("integer"), start_time=llm.nullable("string"),
        duration_minutes={"type": "integer"}, cost_per_person_inr={"type": "number"},
    )},
)


def understand_request(prompt: str, ctx: dict[str, Any], history: str = "") -> tuple[dict[str, Any], str]:
    trip = ctx["trip"]
    text = f"{history}\n{prompt}" if history else prompt
    rules = {
        "kind": "NEW" if not ctx["current"] else "ADD" if _ADD_REQUEST.match(prompt or "") else "REVISE" if CHEAPER_WORDS.search(prompt or "") else "NEW",
        "destination": extract_destination(text) or None,
        "transport_mode": infer_transport_mode(text),
        "start_date": parse_prompt_date(text),
        "days": parse_prompt_days(text),
        "include_hotel": _wants_hotel(text),
        "budget_inr": parse_prompt_budget(text),
        "budget_scope": "PER_PERSON" if PER_PERSON_WORDS.search(text) else "GROUP",
        "must_do": [],
    }
    answer, engine = llm.complete_json(
        "You read a group's travel request and extract only what it says. Use null for anything not stated; never guess. "
        "kind: ADD to put one more thing into the current plan, REVISE to change the current plan, NEW for a fresh plan "
        "(always NEW when there is no current plan or a different destination is named). "
        "destination: the one Indian city or region to visit, never the starting point. "
        "transport_mode: only if a way of travelling is named. start_date: YYYY-MM-DD only if a date is named; "
        "without a year, the next time it comes round. days: total days if a length is named (3 nights = 4 days). "
        "include_hotel: false only if they say they need none or it is a day trip. budget_scope PER_PERSON only if said. "
        "must_do: every particular place, meal or activity they say they want in the plan, and nothing you add yourself; empty for general "
        "tastes such as 'we love food' or for things they do not want. title: short, naming the place, e.g. 'Dinner at Thalassa'. "
        "day: the day of the trip they give (1 is the first day, -1 the last day or last evening), else null. "
        "start_time: HH:MM if they give a time or part of the day (morning 09:00, afternoon 14:00, evening 18:00, dinner 19:30), else null. "
        "duration_minutes and cost_per_person_inr: realistic estimates.",
        f"Today: {ist_today()}\nTrip title: {trip['title']}\nTrip dates: {trip['start_date']} to {trip['end_date']}\n"
        f"Current plan: {(ctx['current'] or {}).get('summary') or 'none'}\n"
        + (f"Earlier messages:\n{history}\n" if history else "") + f"Request: {prompt}",
        _REQUEST_SCHEMA, name="trip_request", timeout=15.0,
    )
    if not answer:
        return rules, engine
    asked = dict(answer)
    asked["start_date"] = parse_day(asked["start_date"])
    # A date, length or budget the text does not contain is a guess, so it is dropped.
    if asked["start_date"] and not re.search(r"\d", text):
        asked["start_date"] = None
    if asked["days"] and not 1 <= asked["days"] <= MAX_TRIP_DAYS:
        asked["days"] = None
    if asked["budget_inr"] and str(int(asked["budget_inr"])) not in re.sub(r"[,\s]", "", text) and not rules["budget_inr"]:
        asked["budget_inr"] = None
    asked["budget_scope"] = rules["budget_scope"]
    if asked["days"] and not re.search(r"\d|day|night|week", text.lower()):
        asked["days"] = None
    if asked["transport_mode"] and not rules["transport_mode"]:
        asked["transport_mode"] = None
    if not ctx["current"]:
        asked["kind"] = "NEW"
    asked["include_hotel"] = rules["include_hotel"]
    # Only wishes that use the group's own words count.
    asked["must_do"] = [w for w in asked.get("must_do") or [] if _place_words(w["title"]) & _place_words(text)][:10]
    asked["destination"] = (asked["destination"] or "").strip() or None
    current_dest = plan_destination(ctx["current"])
    title_city = places.find_known_city(ctx["trip"]["title"])
    if current_dest and asked["destination"] and title_city and title_city not in places.known_cities(text) \
            and places.find_known_city(asked["destination"]) == title_city:
        asked["destination"] = None  # copied from the trip's name; the request itself did not mention it
    if asked["kind"] == "REVISE" and asked["destination"] and current_dest and not places.same_place(asked["destination"], current_dest):
        asked["kind"] = "NEW"
    return asked, engine


# ---------------------------------------------------------------------------
# Step 2: dates, travel and stay, worked out from facts
# ---------------------------------------------------------------------------


def _decide_dates(req: dict[str, Any], ctx: dict[str, Any], user_id: int, notes: list[str]) -> tuple[date, date, dict[str, date]]:
    """Return the plan's first and last day, and the trip dates to change (if any) to fit them."""
    trip = ctx["trip"]
    start, end = trip["start_date"], trip["end_date"]
    length = (end - start).days + 1
    is_organizer = int(trip["organizer_id"]) == int(user_id)
    wanted, days = req.get("start_date"), req.get("days")

    if wanted and not start <= wanted <= end:
        if is_organizer:
            new_end = wanted + timedelta(days=(days or length) - 1)
            check_trip_dates(wanted, new_end)
            notes.append(f"Trip dates moved to {fmt_day(wanted)} - {fmt_day(new_end)}.")
            return wanted, new_end, {"start_date": wanted, "end_date": new_end}
        notes.append(
            f"{fmt_day(wanted)} is outside the trip dates. This draft uses the existing dates "
            f"({fmt_day(start)} to {fmt_day(end)}). The organizer can change them."
        )
        wanted = None
    if end < ist_today():
        raise DomainError("This trip's dates have passed. Change the dates first, or name a new date.")

    plan_start = max(wanted or start, ist_today())
    plan_end = plan_start + timedelta(days=days - 1) if days else end
    if plan_end > end:
        if is_organizer:
            check_trip_dates(start, plan_end)
            notes.append(f"Trip extended to {fmt_day(plan_end)} to fit {days} days.")
            return plan_start, plan_end, {"start_date": start, "end_date": plan_end}
        notes.append(f"The trip ends on {fmt_day(end)}, so the plan is shorter than the {days} days asked for.")
        plan_end = end
    return plan_start, plan_end, {}


def _travel_groups(ctx: dict[str, Any], destination: str) -> dict[str, list[int]]:
    """Members by the city they leave from. Anyone already at the destination does not travel."""
    groups: dict[str, list[int]] = {}
    for m in ctx["members"]:
        origin = (m["joining_city"] or DEFAULT_ORIGIN).strip()
        known = places.find_known_city(origin)
        origin = places.DESTINATIONS[known]["name"] if known else origin
        if not places.same_place(origin, destination):
            groups.setdefault(origin, []).append(int(m["user_id"]))
    return groups


def build_transport_legs(
    ctx: dict[str, Any], destination: str, mode: str, first_day: date, last_day: date
) -> list[dict[str, Any]]:
    """One leg out and one back for each starting city, so everyone travels from where they actually live."""
    if mode == "NONE":
        return []
    legs = []
    for origin, user_ids in _travel_groups(ctx, destination).items():
        est = places.travel_estimate(origin, destination, mode)
        duration = timedelta(hours=est["hours"])
        depart = at_ist(first_day, _earliest_departure(ctx, set(user_ids)))
        for role, a, b, start in (
            ("outbound", origin, destination, depart),
            ("return", destination, origin, at_ist(last_day, RETURN_DEPARTS)),
        ):
            legs.append({
                "kind": "FLIGHT" if mode == "FLIGHT" else "TRANSFER",
                "title": f"{MODE_LABEL[mode]} from {a} to {b}",
                "start": start, "end": start + duration, "fixed": True, "user_ids": user_ids,
                "est_cost_inr": est["fare_inr"] * len(user_ids),
                "supplier_meta": {
                    "role": role, "mode": mode, "origin": a, "destination": destination, "seats": len(user_ids),
                    "price_source": "distance_estimate", "distance_km": est["distance_km"], "hours": est["hours"],
                },
            })
    return legs


def _arrival(transport: list[dict[str, Any]], first_day: date) -> datetime:
    return max((l["end"] for l in transport if l["supplier_meta"]["role"] == "outbound"), default=at_ist(first_day, DAY_OPENS))


def _choose_transport(
    req: dict[str, Any], ctx: dict[str, Any], destination: str, first_day: date, last_day: date,
    budget: float | None, trace: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    def fits(legs: list[dict[str, Any]]) -> bool:
        return _arrival(legs, first_day) + timedelta(hours=3) <= at_ist(last_day, RETURN_DEPARTS)

    asked = req.get("transport_mode")
    if asked:
        legs = build_transport_legs(ctx, destination, asked, first_day, last_day)
        if legs and not fits(legs):
            hours = max(l["supplier_meta"]["hours"] for l in legs)
            raise DomainError(
                f"Going by {MODE_LABEL[asked].lower()} takes about {hours:g} hours each way, too long for this trip. "
                "Try a flight, or make the trip longer."
            )
        return asked, legs

    options = {m: build_transport_legs(ctx, destination, m, first_day, last_day) for m in ("TRAIN", "FLIGHT")}
    if not options["TRAIN"]:
        return "NONE", []
    farthest = max(l["supplier_meta"]["hours"] for l in options["TRAIN"])
    mode = "TRAIN" if farthest <= 9 and fits(options["TRAIN"]) else "FLIGHT"
    cost = sum(l["est_cost_inr"] for l in options[mode])
    if mode == "FLIGHT" and budget and cost > 0.6 * budget and farthest <= 14 and fits(options["TRAIN"]):
        trace.append({
            "step": "choose_transport", "status": "corrected",
            "self_correction": f"Flights (INR {cost:,.0f}) would use most of the INR {budget:,.0f} budget, so the plan uses trains.",
        })
        mode = "TRAIN"
    return mode, options[mode]


def _day_windows(first_day: date, last_day: date, arrival: datetime, has_return: bool, leaves: datetime | None = None) -> list[Window]:
    """When the whole group is at the destination and free, day by day. `leaves`: when the first of them sets off home."""
    windows = []
    for n in range((last_day - first_day).days + 1):
        day = first_day + timedelta(days=n)
        opens = max(at_ist(day, DAY_OPENS), arrival + timedelta(minutes=30) if arrival.date() >= day else at_ist(day, DAY_OPENS))
        closes = at_ist(day, time(16, 30) if has_return and day == last_day else DAY_CLOSES)
        if leaves:
            closes = min(closes, leaves - timedelta(minutes=30))
        if closes - opens >= timedelta(hours=1):
            windows.append((opens, closes))
    return windows


def _next_fit(windows: list[Window], start: datetime, duration: timedelta) -> datetime | None:
    """The earliest start at or after the given time that fits inside a free window."""
    for opens, closes in windows:
        begin = max(start, opens)
        if begin + duration <= closes:
            return begin
    return None


def _without(windows: list[Window], legs: list[dict[str, Any]]) -> list[Window]:
    """The free time that is left around these legs, with half an hour to get from one to the next."""
    gap = timedelta(minutes=30)
    for leg in legs:
        cut = []
        for opens, closes in windows:
            if leg["end"] <= opens or leg["start"] >= closes:
                cut.append((opens, closes))
                continue
            cut += [(a, b) for a, b in ((opens, leg["start"] - gap), (leg["end"] + gap, closes)) if b - a >= timedelta(hours=1)]
        windows = cut
    return windows


# ---------------------------------------------------------------------------
# Step 3: activities
# ---------------------------------------------------------------------------

_ACTIVITY = llm.obj(
    start_time={"type": "string"}, duration_minutes={"type": "integer"},
    title={"type": "string"}, kind=llm.enum("ATTRACTION", "ACTIVITY"), slot_id=llm.nullable("integer"),
    cost_per_person_inr={"type": "number"}, why={"type": "string"},
)


def _plan_schema(days: list[str]) -> dict[str, Any]:
    """Every free day is its own required key, so the model cannot skip one."""
    return llm.obj(
        summary={"type": "string"},
        hotel_area={"type": "string"},
        hotel_price_per_room_night_inr={"type": "number"},
        days=llm.obj(**{day: {"type": "array", "items": _ACTIVITY, "minItems": 1} for day in days}),
    )


def _slot_line(s: dict[str, Any]) -> str:
    a, b = s["window_start"].astimezone(IST), s["window_end"].astimezone(IST)
    return (
        f"slot_id {s['slot_id']}: {s['poi_name']} ({s['circuit']}), {s['city']}, {a:%Y-%m-%d %H:%M}-{b:%H:%M}, "
        f"INR {float(s['price_inr']):g} each, {s['seats_remaining']} seats left"
    )


def _ask_for_activities(
    prompt: str, ctx: dict[str, Any], destination: str, windows: list[Window], slots: list[dict[str, Any]],
    budget_left: float | None, needs_hotel: bool, revise: bool, planned: list[str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    n = len(ctx["members"])
    free = "\n".join(f"{a.astimezone(IST):%Y-%m-%d (%A)}: free {a.astimezone(IST):%H:%M}-{b.astimezone(IST):%H:%M}" for a, b in windows)
    current = ""
    if revise and ctx["current"]:
        current = "Current plan (keep whatever the request does not ask to change):\n" + "\n".join(
            f"- {l['span_start'].astimezone(IST):%Y-%m-%d %H:%M} {l['title']}" for l in ctx["current"]["legs"]
            if l["kind"] in ("ATTRACTION", "ACTIVITY")
        ) + "\n"
    if planned:
        current += "Already in the plan, so do not add any of these again:\n" + "\n".join(f"- {t}" for t in planned) + "\n"
    answer, engine = llm.complete_json(
        f"You plan what a group of {n} does on a trip in India. Travel and hotel check-in are already booked in; plan only activities.\n"
        "Rules:\n"
        f"- Plan every free day: aim for {min(3, _max_activities_per_day(ctx))} activities a day, never more. "
        "At most one meal a day; the rest are sights and experiences. Never repeat a place. Times are local (IST), 24-hour HH:MM, inside the free hours, "
        "with 30 minutes or more between activities.\n"
        f"- Name real, specific places in or near {destination}. No generic titles such as 'city tour' or 'explore the city'.\n"
        "- For a place in the ticket list, use its slot_id and that exact date and time, and prefer these places. "
        "Otherwise slot_id is null. Never invent a slot_id.\n"
        "- Follow every 'must' preference, and as many of the others as you can. Say in 'why' which preference or wish an activity serves.\n"
        "- cost_per_person_inr is a realistic estimate (0 if free). Stay within the budget left.\n"
        "- summary: one plain sentence under 140 characters, no emojis.",
        f"Request: {prompt}\nDestination: {destination}\nFree time:\n{free}\n"
        f"Preferences:\n{chr(10).join(describe_preferences(ctx)) or 'none given'}\n"
        + (f"Budget left for activities{' and hotel' if needs_hotel else ''}: INR {max(0, budget_left):,.0f} for the whole group\n" if budget_left is not None else "")
        + current + f"Ticket slots:\n{chr(10).join(_slot_line(s) for s in slots) or 'none'}",
        _plan_schema(list(dict.fromkeys(f"{a.astimezone(IST):%Y-%m-%d}" for a, _ in windows))), name="trip_plan", timeout=40.0,
    )
    if answer:
        answer["activities"] = [
            {**a, "date": day} for day, items in (answer.get("days") or {}).items() for a in items or [] if isinstance(a, dict)
        ]
    return answer, engine


def _slot_leg(slot: dict[str, Any], seats: int, destination: str, why: str = "") -> dict[str, Any]:
    return {
        "kind": "ATTRACTION", "title": f"{slot['poi_name']} — {slot['circuit']}"[:170],
        "poi_id": slot["poi_id"], "slot_id": slot["slot_id"], "start": slot["window_start"], "end": slot["window_end"],
        "fixed": True, "est_cost_inr": float(slot["price_inr"]) * seats,
        "supplier_meta": {
            "circuit": slot["circuit"], "seats": seats, "destination": destination, "price_source": "ticket_price",
            **({"why": why[:200]} if why else {}),
        },
    }


def _place_words(title: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", title.lower())) - {"visit", "explore", "the", "and", "tour", "lunch", "dinner", "circuit", "entry", "morning", "evening"}


_COMMON_WORDS = {
    "beach", "fort", "temple", "market", "lake", "museum", "palace", "garden", "park", "restaurant", "cafe", "food", "local", "with", "for",
    "sunset", "sunrise", "view", "breakfast", "from", "old", "city", "house", "walk", "ride", "boat", "trip",
}


def _same_visit(a: str, b: str, destination: str) -> bool:
    """Whether two titles name the same place or activity, judged by their distinctive words."""
    ignore = _COMMON_WORDS | _place_words(destination)
    one, two = _place_words(a) - ignore, _place_words(b) - ignore
    return bool(one and two) and len(one & two) >= min(2, len(one), len(two))


def _wish_legs(
    ctx: dict[str, Any], wishes: list[dict[str, Any]], destination: str, first_day: date, last_day: date,
    windows: list[Window], slots: list[dict[str, Any]], trace: list[dict[str, Any]], notes: list[str],
) -> list[dict[str, Any]]:
    """What the group asked for by name goes in first, on the day and at the time they gave."""
    n, legs = len(ctx["members"]), []
    days = list(dict.fromkeys(w[0].astimezone(IST).date() for w in windows))
    # Wishes with a day come first, so an undated one never takes their place.
    for wish in sorted(wishes, key=lambda w: (w.get("day") is None, not w.get("start_time"))):
        title = re.sub(r"\s+", " ", str(wish["title"])).strip()[:170]
        if not title or not days:
            continue
        day = None
        if wish.get("day"):
            day = last_day + timedelta(days=wish["day"] + 1) if wish["day"] < 0 else first_day + timedelta(days=wish["day"] - 1)
        clock = parse_clock(wish.get("start_time")) or (
            time(19, 30) if re.search(r"\bdinner\b", title, re.I) else time(13, 0) if re.search(r"\blunch\b", title, re.I) else time(10, 0)
        )
        free = _without(windows, legs)
        tickets = [s for s in slots if _same_visit(title, s["poi_name"], destination)
                   and any(lo <= s["window_start"] and s["window_end"] <= hi for lo, hi in free)]
        if tickets:
            wanted = at_ist(day or tickets[0]["window_start"].astimezone(IST).date(), clock)
            leg = _slot_leg(min(tickets, key=lambda s: abs(s["window_start"] - wanted)), n, destination, "You asked for this")
        else:
            planned = [l["start"].astimezone(IST).date() for l in legs]
            target = day or min(days, key=lambda d: (planned.count(d), d))
            duration = timedelta(minutes=max(30, min(360, int(wish.get("duration_minutes") or 90))))
            start = _next_fit([w for w in free if w[0].astimezone(IST).date() == target], at_ist(target, clock), duration)
            # An evening wish on the day they travel home belongs to the evening before.
            if not start and wish.get("day") == -1 and target - timedelta(days=1) in days:
                before = target - timedelta(days=1)
                start = _next_fit([w for w in free if w[0].astimezone(IST).date() == before], at_ist(before, clock), duration)
            start = start or _next_fit(free, at_ist(target, DAY_OPENS), duration) or _next_fit(free, free[0][0] if free else at_ist(target, clock), duration)
            if not start:
                notes.append(f"There was no free time for {title}, so it is not in the plan.")
                continue
            leg = {
                "kind": wish.get("kind") or "ACTIVITY", "title": title, "start": start, "end": start + duration, "fixed": False,
                "est_cost_inr": round(max(0.0, min(10000.0, float(wish.get("cost_per_person_inr") or 0)))) * n,
                "supplier_meta": {"destination": destination, "price_source": "ai_estimate", "why": "You asked for this"},
            }
        leg["wish"] = True
        legs.append(leg)
        asked = at_ist(day, clock) if day and wish.get("start_time") else None
        trace.append({"step": "place_wish", "status": "done", "title": leg["title"], "when": fmt_when(leg["start"])})
        if wish.get("day") == -1 and leg["start"].astimezone(IST).date() == last_day - timedelta(days=1):
            continue  # everyone leaves on the last day, so this is their last evening
        if (asked and abs(leg["start"] - asked) >= timedelta(minutes=30)) or (day and leg["start"].astimezone(IST).date() != day):
            notes.append(f"{leg['title']} is on {fmt_when(leg['start'])}, the closest time that works.")
    if legs:
        notes.insert(0, "Your picks are in: " + ", ".join(
            f"{re.sub(r' — .*', '', l['title'])} ({fmt_when(l['start'])})" for l in sorted(legs, key=lambda l: l["start"])) + ".")
    return legs


def _check_activities(
    answer: dict[str, Any], ctx: dict[str, Any], destination: str, windows: list[Window],
    slots: list[dict[str, Any]], trace: list[dict[str, Any]], wishes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Keep only what matches the facts; anything corrected or refused is written to the trace."""
    n = len(ctx["members"])
    by_id = {int(s["slot_id"]): s for s in slots}
    per_day: dict[date, int] = {}
    for w in wishes or []:
        wish_day = w["start"].astimezone(IST).date()
        per_day[wish_day] = per_day.get(wish_day, 0) + 1
    seen: set[str] = set()
    legs = []

    def refuse(title: str, reason: str) -> None:
        trace.append({"step": "check_activity", "status": "refused", "title": title, "self_correction": reason})

    # Ticketed visits first, so an untimed repeat of the same place is the one that goes.
    for a in sorted(answer.get("activities") or [], key=lambda x: x.get("slot_id") is None):
        title = re.sub(r"\s+", " ", str(a.get("title") or "")).strip()[:170]
        day, clock = parse_day(a.get("date")), parse_clock(a.get("start_time"))
        slot = by_id.get(int(a["slot_id"])) if a.get("slot_id") is not None else None
        if a.get("slot_id") is not None and not slot:
            refuse(title, "The ticket slot it named does not exist on these dates, so it became an untimed visit.")
        if slot:
            leg = _slot_leg(slot, n, destination, str(a.get("why") or ""))
            if not any(lo <= leg["start"] and leg["end"] <= hi for lo, hi in windows):
                refuse(leg["title"], "Its ticket time falls while the group is travelling.")
                continue
            key = slot["poi_name"].lower()
        else:
            if not title or not day or not clock:
                refuse(title or "Untitled", "It had no usable date or time.")
                continue
            duration = timedelta(minutes=max(30, min(360, int(a.get("duration_minutes") or 90))))
            start = _next_fit(windows, at_ist(day, clock), duration)
            if not start:
                refuse(title, "There was no free time left for it.")
                continue
            if start != at_ist(day, clock):
                trace.append({
                    "step": "check_activity", "status": "corrected", "title": title,
                    "self_correction": f"Moved to {fmt_when(start)}, when the whole group is there.",
                })
            leg = {
                "kind": a["kind"] if a.get("kind") in ("ATTRACTION", "ACTIVITY") else "ACTIVITY",
                "title": title, "start": start, "end": start + duration, "fixed": False,
                "est_cost_inr": round(max(0.0, min(10000.0, float(a.get("cost_per_person_inr") or 0)))) * n,
                "supplier_meta": {"destination": destination, "price_source": "ai_estimate", "why": str(a.get("why") or "")[:200]},
            }
            words = _place_words(title)
            if any(l.get("slot_id") and len(words & _place_words(l["title"])) >= 2 for l in legs):
                refuse(title, "It repeats a ticketed visit already in the plan.")
                continue
            other = places.find_known_city(title)
            if other and not places.same_place(other, destination):
                refuse(title, f"It is in {places.DESTINATIONS[other]['name']}, not {destination}.")
                continue
            key = title.lower()
        leg_day = leg["start"].astimezone(IST).date()
        if key in seen:
            continue
        if any(_same_visit(leg["title"], w["title"], destination) for w in wishes or []):
            refuse(leg["title"], "The group's own wish for it is already in the plan.")
            continue
        if per_day.get(leg_day, 0) >= _max_activities_per_day(ctx):
            refuse(leg["title"], f"That day already has {_max_activities_per_day(ctx)} activities, the most allowed.")
            continue
        seen.add(key)
        per_day[leg_day] = per_day.get(leg_day, 0) + 1
        legs.append(leg)
    return legs


def _rules_activities(
    ctx: dict[str, Any], destination: str, windows: list[Window], slots: list[dict[str, Any]], planned: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """A plain plan for when no model is reachable: ticketed places first, then well-known sights, never the same one twice."""
    n = len(ctx["members"])
    legs: list[dict[str, Any]] = []
    used_words = [_place_words(l["title"]) for l in planned or []]
    used_slots: set[int] = set()
    sights = [s for s in places.SIGHTS.get(places.find_known_city(destination) or "", [])
              if not any(len(_place_words(s[0]) & w) >= 2 for w in used_words)]
    per_day = min(2, _max_activities_per_day(ctx))
    for opens, closes in windows:
        day = opens.astimezone(IST).date()
        today: list[dict[str, Any]] = []
        slot = next((s for s in slots if s["poi_id"] not in used_slots and opens <= s["window_start"] and s["window_end"] <= closes), None)
        if slot:
            used_slots.add(slot["poi_id"])
            today.append(_slot_leg(slot, n, destination))
        for clock in (time(10, 0), time(15, 30)):
            if len(today) >= per_day:
                break
            name, hours, cost = sights[0] if sights else (f"Free time in {destination}", 2, 0)
            start = max(opens, at_ist(day, clock))
            end = start + timedelta(hours=hours)
            if end > closes or any(start < l["end"] and l["start"] < end for l in today) or (not sights and today):
                continue
            if sights:
                sights.pop(0)
            today.append({
                "kind": "ACTIVITY" if name.startswith("Free time") else "ATTRACTION", "title": name, "start": start, "end": end, "fixed": False,
                "est_cost_inr": float(cost * n), "supplier_meta": {"destination": destination, "price_source": "typical_rate"},
            })
        legs += today
    return legs


def _hotel_leg(ctx: dict[str, Any], destination: str, arrival: datetime, last_day: date, area: str, price: float, source: str) -> dict[str, Any] | None:
    guests = [m for m in ctx["members"] if not places.same_place(m["joining_city"] or DEFAULT_ORIGIN, destination)]
    if not guests:
        return None
    check_in = max(arrival + timedelta(minutes=30), at_ist(arrival.astimezone(IST).date(), time(13, 0)))
    nights = (last_day - check_in.astimezone(IST).date()).days
    if nights < 1:
        return None
    rooms = math.ceil(len(guests) / 2)
    where = f"{area}, {destination}" if area and destination.lower() not in area.lower() else area or destination
    return {
        "kind": "HOTEL", "title": f"Hotel in {where}: {nights} night{'s' if nights > 1 else ''}, {rooms} room{'s' if rooms > 1 else ''}"[:170],
        "start": check_in, "end": check_in + timedelta(hours=1), "fixed": False,
        "est_cost_inr": round(price) * rooms * nights,
        "supplier_meta": {
            "destination": destination, "rooms": rooms, "nights": nights, "price_per_room_night_inr": round(price), "price_source": source,
        },
    }


def _fit_hotel_to_budget(hotel: dict[str, Any], budget: float | None, travel_cost: float, trace: list[dict[str, Any]]) -> None:
    """Pick a cheaper room rate when travel and stay would leave under a tenth of the budget for everything else."""
    meta = hotel["supplier_meta"]
    room_nights = meta["rooms"] * meta["nights"]
    if not budget or travel_cost + hotel["est_cost_inr"] <= 0.9 * budget:
        return
    rate = max(CHEAPEST_ROOM_NIGHT_INR, math.floor((0.9 * budget - travel_cost) / room_nights / 100) * 100)
    if rate < meta["price_per_room_night_inr"]:
        trace.append({
            "step": "budget_check", "status": "corrected", "title": hotel["title"],
            "self_correction": f"Room rate lowered from INR {meta['price_per_room_night_inr']:,.0f} to INR {rate:,.0f} a night to fit the budget.",
        })
        meta["price_per_room_night_inr"] = rate
        hotel["est_cost_inr"] = rate * room_nights


def _trim_to_budget(legs: list[dict[str, Any]], budget: float | None, trace: list[dict[str, Any]], notes: list[str]) -> list[dict[str, Any]]:
    """Drop the dearest extras first. Ticketed places go last, and no day is left empty."""
    total = sum(l["est_cost_inr"] for l in legs)
    if not budget or total <= budget:
        return legs
    kept = list(legs)
    extras = [l for l in legs if l["kind"] in ("ATTRACTION", "ACTIVITY")]
    if total - sum(l["est_cost_inr"] for l in extras) < budget:
        for leg in sorted(extras, key=lambda l: (bool(l.get("slot_id")), -l["est_cost_inr"])):
            day = leg["start"].astimezone(IST).date()
            same_day = [l for l in kept if l in extras and l["start"].astimezone(IST).date() == day]
            if total <= budget:
                break
            if leg.get("wish") or not leg["est_cost_inr"] or len(same_day) < 2:
                continue
            kept.remove(leg)
            total -= leg["est_cost_inr"]
            trace.append({
                "step": "budget_check", "status": "corrected", "title": leg["title"],
                "self_correction": f"Left out to stay within the INR {budget:,.0f} budget (saves INR {leg['est_cost_inr']:,.0f}).",
            })
    if total > budget:
        notes.append(f"This plan is INR {total - budget:,.0f} over the INR {budget:,.0f} budget. A shorter or cheaper way to travel would help most.")
    return kept


# ---------------------------------------------------------------------------
# Step 4: PostgreSQL decides
# ---------------------------------------------------------------------------


def _insert_leg(cur: Any, itinerary_id: int, seq: int, leg: dict[str, Any], user_ids: list[int]) -> int:
    cur.execute(
        "INSERT INTO itinerary_leg (itinerary_id, poi_id, slot_id, seq, kind, title, span, est_cost_inr, supplier_meta) "
        "VALUES (%s, %s, %s, %s, %s, %s, tstzrange(%s, %s), %s, %s::jsonb) RETURNING leg_id",
        (itinerary_id, leg.get("poi_id"), leg.get("slot_id"), seq, leg["kind"], leg["title"], leg["start"], leg["end"],
         leg["est_cost_inr"], json.dumps(leg["supplier_meta"])),
    )
    leg_id = cur.fetchone()["leg_id"]
    for uid in user_ids:
        cur.execute("INSERT INTO leg_participant (leg_id, user_id) VALUES (%s, %s)", (leg_id, uid))
    return leg_id


def place_leg(
    cur: Any, itinerary_id: int, seq: int, leg: dict[str, Any], user_ids: list[int], windows: list[Window], trace: list[dict[str, Any]]
) -> int | None:
    """Insert a leg. If the database says someone is double-booked, move it past the clash and try again."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        cur.execute("SAVEPOINT place_leg")
        try:
            leg_id = _insert_leg(cur, itinerary_id, seq, leg, user_ids)
            cur.execute("RELEASE SAVEPOINT place_leg")
            trace.append({
                "step": f"insert_leg_{seq}", "attempt": attempt, "status": "accepted_by_postgres",
                "title": leg["title"], "when": fmt_when(leg["start"]),
            })
            return leg_id
        except psycopg.errors.ExclusionViolation as exc:
            cur.execute("ROLLBACK TO SAVEPOINT place_leg")
            entry = {
                "step": f"insert_leg_{seq}", "attempt": attempt, "status": "rejected_by_postgres", "title": leg["title"],
                "when": fmt_when(leg["start"]), "sqlstate": exc.sqlstate, "constraint": exc.diag.constraint_name,
                "db_error": exc.diag.message_primary,
            }
            trace.append(entry)
            if leg.get("fixed"):
                entry["self_correction"] = "Its time is fixed and someone is busy then, so it was left out."
                return None
            cur.execute(
                "SELECT MAX(upper(span)) AS free_from FROM leg_participant "
                "WHERE itinerary_id = %s AND user_id = ANY(%s) AND span && tstzrange(%s, %s)",
                (itinerary_id, user_ids, leg["start"], leg["end"]),
            )
            duration = leg["end"] - leg["start"]
            start = _next_fit(windows, cur.fetchone()["free_from"] + timedelta(minutes=30), duration)
            if not start:
                entry["self_correction"] = "No free time was left on the trip, so it was left out."
                return None
            leg = {**leg, "start": start, "end": start + duration}
            entry["self_correction"] = f"Moved to {fmt_when(start)}, after the clash."
    return None


def _renumber(cur: Any, itinerary_id: int) -> None:
    """Number legs in time order. Two passes, because (itinerary, seq) must stay unique at every step."""
    cur.execute("UPDATE itinerary_leg SET seq = seq + 10000 WHERE itinerary_id = %s", (itinerary_id,))
    cur.execute(
        "UPDATE itinerary_leg l SET seq = o.n FROM (SELECT leg_id, ROW_NUMBER() OVER (ORDER BY lower(span), leg_id) AS n "
        "FROM itinerary_leg WHERE itinerary_id = %s) o WHERE o.leg_id = l.leg_id",
        (itinerary_id,),
    )


def _new_version(cur: Any, trip_id: int, summary: str) -> int:
    # Locks the trip so two drafts at once get different version numbers.
    cur.execute("SELECT 1 FROM trip WHERE trip_id = %s FOR UPDATE", (trip_id,))
    cur.execute(
        "INSERT INTO itinerary (trip_id, version, status, summary) "
        "SELECT %s, COALESCE(MAX(version), 0) + 1, 'DRAFT', %s FROM itinerary WHERE trip_id = %s RETURNING itinerary_id",
        (trip_id, summary, trip_id),
    )
    return int(cur.fetchone()["itinerary_id"])


def _save_log(collection: str, doc: dict[str, Any]) -> str | None:
    try:
        clean = json.loads(json.dumps(doc, default=str))
        return str(get_mongo_db()[collection].insert_one({**clean, "created_at": datetime.now(timezone.utc).isoformat()}).inserted_id)
    except (RuntimeError, PyMongoError) as exc:
        logger.info("AI log not saved: %s", type(exc).__name__)
        return None


def _result(
    trip_id: int, user_id: int, itinerary_id: int, prompt: str, engine: str, request: dict[str, Any],
    answer: dict[str, Any] | None, trace: list[dict[str, Any]], notes: list[str],
) -> dict[str, Any]:
    itinerary = next(i for i in itinerary_repo.list_trip_itineraries(trip_id) if int(i["itinerary_id"]) == itinerary_id)
    base = {"trip_id": trip_id, "itinerary_id": itinerary_id, "user_id": user_id, "prompt": prompt, "engine": engine}
    draft_id = _save_log("itinerary_drafts", {**base, "request": request, "model_answer": answer})
    convo_id = _save_log("llm_conversations", {**base, "draft_doc_id": draft_id, "trace": trace, "notes": notes})
    return {
        "itinerary": itinerary, "legs": itinerary["legs"], "engine": engine, "notes": notes,
        "mongo_conversation_id": convo_id, "mongo_draft_id": draft_id, "self_correction_trace": trace,
    }


# ---------------------------------------------------------------------------
# Public operations
# ---------------------------------------------------------------------------


def draft_itinerary_with_self_correction(
    trip_id: int, user_id: int, prompt: str, inject_overlap_test: bool = False, history: str = "",
    overrides: dict[str, Any] | None = None, whole_plan: bool = False,
) -> dict[str, Any]:
    """`whole_plan`: never answer with a single added stop, only with a full plan."""
    ctx = load_context(trip_id)
    trace: list[dict[str, Any]] = []
    notes: list[str] = []
    req, engine = understand_request(prompt, ctx, history)
    req.update({k: v for k, v in (overrides or {}).items() if v is not None})
    trace.append({"step": "understand_request", "engine": engine, "status": "done", "request": {k: str(v) if isinstance(v, date) else v for k, v in req.items()}})

    if req["kind"] == "ADD" and whole_plan:
        req["kind"] = "REVISE" if ctx["current"] else "NEW"
    if req["kind"] == "ADD" and ctx["current"]:
        return _draft_addition(ctx, user_id, prompt, req, trace, notes)

    destination = req["destination"] or trip_destination(ctx["trip"], ctx["current"])
    if not destination:
        raise DomainError("Which city would you like to visit? Name it and I'll plan the trip.")
    known = places.find_known_city(destination)
    destination = places.DESTINATIONS[known]["name"] if known else destination
    first_day, last_day, new_dates = _decide_dates(req, ctx, user_id, notes)

    n = len(ctx["members"])
    budget = ctx["budget_inr"]
    if req["budget_inr"]:
        budget = req["budget_inr"] * (n if req.get("budget_scope") == "PER_PERSON" else 1)
        if int(ctx["trip"]["organizer_id"]) == int(user_id):
            trip_repo.update_trip(trip_id, {"group_budget_inr": budget})
            notes.append(f"Group budget set to INR {budget:,.0f}.")
        else:
            notes.append(f"Used INR {budget:,.0f} as the draft target. The group budget stays as set by the organizer.")
    mode, transport = _choose_transport(req, ctx, destination, first_day, last_day, budget, trace)
    arrival = _arrival(transport, first_day)
    windows = _day_windows(first_day, last_day, arrival, bool(transport))
    longest = max((l for l in transport if l["supplier_meta"]["role"] == "outbound"), key=lambda l: l["end"] - l["start"], default=None)
    if longest and longest["end"] - longest["start"] >= timedelta(hours=18):
        hours = round((longest["end"] - longest["start"]).total_seconds() / 3600)
        days_there = len(windows)
        notes.append(f"{longest['title']} takes about {hours} hours each way, which leaves {days_there} day{'s' if days_there != 1 else ''} there. Ask for a flight or more days to see more.")
    slots = [s for s in list_window_slots(first_day, last_day, n) if places.same_place(s["city"], destination)
             and any(lo <= s["window_start"] and s["window_end"] <= hi for lo, hi in windows)]

    needs_hotel = req["include_hotel"] and last_day > first_day
    spent = sum(l["est_cost_inr"] for l in transport)
    wishes = _wish_legs(ctx, req.get("must_do") or [], destination, first_day, last_day, windows, slots, trace, notes)
    open_windows = _without(windows, wishes)
    open_slots = [s for s in slots if s["slot_id"] not in {w.get("slot_id") for w in wishes}]
    wish_cost = sum(w["est_cost_inr"] for w in wishes)
    answer, plan_engine = _ask_for_activities(
        prompt, ctx, destination, open_windows, open_slots, budget - spent - wish_cost if budget else None, needs_hotel,
        req["kind"] == "REVISE", [f"{w['title']} ({fmt_when(w['start'])})" for w in wishes],
    ) if open_windows else (None, "rules")
    suggested = _check_activities(answer, ctx, destination, open_windows, open_slots, trace, wishes) if answer else []
    activities = wishes + suggested if suggested or not open_windows else []

    def empty_days() -> list[Window]:
        planned_days = {a["start"].astimezone(IST).date() for a in activities}
        return [w for w in windows if w[0].astimezone(IST).date() not in planned_days]

    if activities and empty_days():
        trace.append({
            "step": "choose_activities", "status": "corrected", "title": "Days left empty",
            "self_correction": f"{len(empty_days())} day(s) had nothing planned, so the model was asked again for those.",
        })
        planned = [a["title"] for a in activities]
        used = {a.get("poi_id") for a in activities}
        spent_on_activities = sum(a["est_cost_inr"] for a in activities)
        more, _ = _ask_for_activities(
            prompt, ctx, destination, empty_days(), [s for s in slots if s["poi_id"] not in used],
            budget - spent - spent_on_activities if budget else None, False, False, planned,
        )
        if more:
            fresh = _check_activities(more, ctx, destination, empty_days(), slots, trace)
            activities += [f for f in fresh if not any(len(_place_words(f["title"]) & _place_words(t)) >= 2 for t in planned)]
    if activities:
        used = {a.get("poi_id") for a in activities}
        activities += _rules_activities(ctx, destination, empty_days(), [s for s in slots if s["poi_id"] not in used], activities)
    else:
        plan_engine = "rules"
        activities = wishes + _rules_activities(ctx, destination, open_windows, open_slots, wishes)
        notes.append("The AI model was not available, so this is a basic plan built from rules.")
    trace.append({"step": "choose_activities", "engine": plan_engine, "status": "done", "count": len(activities)})

    legs = list(transport)
    if needs_hotel:
        price = float((answer or {}).get("hotel_price_per_room_night_inr") or 0)
        ok = 500 <= price <= 20000
        old_rate = next((float((l.get("supplier_meta") or {}).get("price_per_room_night_inr") or 0)
                         for l in (ctx["current"] or {}).get("legs", []) if l["kind"] == "HOTEL"), 0.0) if req["kind"] == "REVISE" else 0.0
        if old_rate and CHEAPER_WORDS.search(prompt):
            price, ok = min(price if ok else old_rate, max(CHEAPEST_ROOM_NIGHT_INR, round(old_rate * 0.7 / 100) * 100)), True
        hotel = _hotel_leg(ctx, destination, arrival, last_day, str((answer or {}).get("hotel_area") or "").strip()[:60] if ok else "",
                           price if ok else TYPICAL_ROOM_NIGHT_INR, "ai_estimate" if ok else "typical_rate")
        if hotel:
            _fit_hotel_to_budget(hotel, budget, spent, trace)
            legs.append(hotel)
    legs += sorted((a for a in activities if a["fixed"]), key=lambda l: l["start"])
    legs += sorted((a for a in activities if not a["fixed"]), key=lambda l: (not l.get("wish"), l["start"]))
    legs = _trim_to_budget(legs, budget, trace, notes)

    if inject_overlap_test:
        movable = next((i for i in range(len(legs) - 1, 0, -1) if not legs[i]["fixed"] and legs[i]["kind"] != "HOTEL"), None)
        target = next((l for l in legs if l["kind"] == "HOTEL"), legs[0])
        if movable is not None and target is not legs[movable]:
            length = legs[movable]["end"] - legs[movable]["start"]
            legs[movable] = {**legs[movable], "start": target["start"], "end": target["start"] + length}
            trace.append({
                "step": "test_overlap", "status": "injected", "title": legs[movable]["title"],
                "self_correction": f"Deliberately moved on top of '{target['title']}' to show the database rule.",
            })

    if new_dates:
        trip_repo.update_trip(trip_id, new_dates)
    everyone = [int(m["user_id"]) for m in ctx["members"]]
    days = (last_day - first_day).days + 1
    summary = str((answer or {}).get("summary") or "").strip()[:200] or (
        f"{days} day{'s' if days > 1 else ''} in {destination}" + (f" by {MODE_LABEL[mode].lower()}" if mode != "NONE" else "")
    )
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            itinerary_id = _new_version(cur, trip_id, summary)
            for seq, leg in enumerate(legs, start=1):
                place_leg(cur, itinerary_id, seq, leg, leg.get("user_ids") or everyone, windows, trace)
            _renumber(cur, itinerary_id)
        conn.commit()
    return _result(trip_id, user_id, itinerary_id, prompt, plan_engine, req, answer, trace, notes)


# -- one more thing for an existing plan ------------------------------------

_ADDITION_SCHEMA = llm.obj(
    title={"type": "string"}, kind=llm.enum("ATTRACTION", "ACTIVITY", "HOTEL", "TRANSFER", "FLIGHT"),
    date=llm.nullable("string"), start_time=llm.nullable("string"), duration_minutes={"type": "integer"},
    cost_per_person_inr={"type": "number"}, slot_id=llm.nullable("integer"),
)


def plan_windows(trip: dict[str, Any], legs: list[dict[str, Any]]) -> list[Window]:
    """Free hours of an existing plan, read from its own travel legs."""
    outbound = [l["span_end"] for l in legs if (l.get("supplier_meta") or {}).get("role") == "outbound"]
    homeward = [l["span_start"] for l in legs if (l.get("supplier_meta") or {}).get("role") == "return"]
    has_return = bool(homeward)
    first, last = trip["start_date"], trip["end_date"]
    if legs:
        last = min(last, max(l["span_start"] for l in legs).astimezone(IST).date()) if has_return else last
        first = max(first, min(l["span_start"] for l in legs).astimezone(IST).date())
    arrival = max(outbound).astimezone(IST) if outbound else at_ist(first, DAY_OPENS)
    return _day_windows(first, last, arrival, has_return, min(homeward, default=None))


def _first_gap(legs: list[dict[str, Any]], windows: list[Window], start: datetime, duration: timedelta) -> datetime | None:
    """Earliest start that fits the free hours without touching any existing leg."""
    begin = _next_fit(windows, start, duration)
    while begin:
        clash = [l["span_end"] for l in legs if l["span_start"] < begin + duration and l["span_end"] > begin]
        if not clash:
            return begin
        begin = _next_fit(windows, max(clash) + timedelta(minutes=30), duration)
    return None


def resolve_addition(ctx: dict[str, Any], legs: list[dict[str, Any]], text: str) -> dict[str, Any]:
    """Work out one new leg from free text, dated inside the trip and placed in a real gap. `moved` says so if the asked time was taken."""
    trip, n = ctx["trip"], len(ctx["members"])
    destination = trip_destination(trip, {"legs": legs}) or trip["title"]
    windows = plan_windows(trip, legs)
    slots = [s for s in list_window_slots(trip["start_date"], trip["end_date"], n)]
    slots = [s for s in slots if places.same_place(s["city"], destination)]

    match = _ADD_REQUEST.match(text or "")
    what = match[1] if match else re.sub(r"@\w+", "", text)
    what = re.sub(r"\s+(?:to|in)\s+(?:the\s+|our\s+|my\s+)?(?:plan|trip|itinerary)\b", "", what, flags=re.I)
    what = re.sub(r"\s+on\s+(?=\d|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)).*$", "", what, flags=re.I)
    what = re.sub(r"^(?:a|an|the)\s+", "", what.strip(" .!,"), flags=re.I) or "Free time"
    title = what[:1].upper() + what[1:]
    if destination.lower() not in title.lower():
        title = f"{title} in {destination}"
    lower = what.lower()
    kind = "HOTEL" if re.search(r"\b(?:hotel|resort|hostel)\b", lower) else (
        "FLIGHT" if infer_transport_mode(lower) == "FLIGHT" else "TRANSFER" if infer_transport_mode(lower) else "ACTIVITY"
    )
    found = {"title": title, "kind": kind, "date": None, "start_time": None, "duration_minutes": 60, "cost_per_person_inr": 0, "slot_id": None}
    answer, engine = llm.complete_json(
        "Turn a request into one activity for a group trip. title: short and specific, naming the place if there is one, no emojis. "
        "date (YYYY-MM-DD) and start_time (HH:MM, 24-hour): only if stated, else null. slot_id: only if the request names that very place "
        "and the time suits; else null. cost_per_person_inr: a realistic estimate, 0 if free.",
        f"Destination: {destination}\nTrip: {trip['start_date']} to {trip['end_date']}\nToday: {ist_today()}\n"
        f"Ticket slots:\n{chr(10).join(_slot_line(s) for s in slots) or 'none'}\nRequest: {text}",
        _ADDITION_SCHEMA, name="trip_addition", timeout=15.0,
    )
    source = "ai_estimate" if answer else "not_priced"
    found.update(answer or {})
    day = day_of_trip(text, trip["start_date"], trip["end_date"])
    if day and not trip["start_date"] <= day <= trip["end_date"]:
        raise DomainError(f"{fmt_day(day)} is outside the trip ({fmt_day(trip['start_date'])} to {fmt_day(trip['end_date'])}).")

    slot = next((s for s in slots if found["slot_id"] is not None and int(s["slot_id"]) == int(found["slot_id"])), None)
    if slot and (not day or slot["window_start"].astimezone(IST).date() == day):
        return {**_slot_leg(slot, n, destination), "engine": engine}

    duration = timedelta(minutes=max(30, min(360, int(found["duration_minutes"] or 60))))
    clock = parse_clock(found["start_time"]) if found["start_time"] else None
    day_windows = [w for w in windows if not day or w[0].astimezone(IST).date() == day]
    if not day_windows:
        raise DomainError("There is no free time on that day of the trip.")
    base = at_ist(day or day_windows[0][0].astimezone(IST).date(), clock or time(10, 0))
    busy = next((l for l in legs if clock and l["span_start"] < base + duration and l["span_end"] > base), None)
    start = base if clock and day and not busy else _first_gap(legs, day_windows, base, duration)
    if not start:
        raise DomainError(
            f"'{busy['title']}' is already at that time and there is no later gap that day. Move or remove it first." if busy
            else "There is no gap left for that. Remove or move something first."
        )
    return {
        "kind": found["kind"], "title": str(found["title"])[:170], "start": start, "end": start + duration, "fixed": False,
        "est_cost_inr": round(max(0.0, min(10000.0, float(found["cost_per_person_inr"] or 0)))) * n,
        "supplier_meta": {"destination": destination, "price_source": source, "added_by_request": True}, "engine": engine,
        **({"moved": f"{fmt_when(base)} clashes with '{busy['title']}', so this is the next free time."} if busy else {}),
    }


def _draft_addition(
    ctx: dict[str, Any], user_id: int, prompt: str, req: dict[str, Any], trace: list[dict[str, Any]], notes: list[str]
) -> dict[str, Any]:
    """'Add X' keeps the latest plan and appends X, as a new draft version."""
    current, trip_id = ctx["current"], int(ctx["trip"]["trip_id"])
    leg = resolve_addition(ctx, current["legs"], prompt)
    engine = leg.pop("engine")
    if leg.get("moved"):
        notes.append(leg.pop("moved"))
    windows = plan_windows(ctx["trip"], current["legs"])
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            itinerary_id = _new_version(cur, trip_id, f"{current['summary']} + {leg['title']}"[:200])
            for seq, old in enumerate(current["legs"], start=1):
                _insert_leg(
                    cur, itinerary_id, seq,
                    {**old, "start": old["span_start"], "end": old["span_end"], "supplier_meta": old["supplier_meta"] or {}},
                    [int(p["user_id"]) for p in old["participants"]],
                )
            placed = place_leg(
                cur, itinerary_id, len(current["legs"]) + 1, leg, [int(m["user_id"]) for m in ctx["members"]], windows, trace
            )
            if placed is None:
                conn.rollback()
                raise ConflictError(f"'{leg['title']}' clashes with something already in the plan. Move that first.")
            _renumber(cur, itinerary_id)
        conn.commit()
    return _result(trip_id, user_id, itinerary_id, prompt, engine, req, {k: str(v) for k, v in leg.items()}, trace, notes)


# -- a different way to travel ----------------------------------------------


def _transport_legs_of(legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [l for l in legs if (l.get("supplier_meta") or {}).get("role") in ("outbound", "return") or
            (l["kind"] in ("FLIGHT", "TRANSFER") and not (l.get("supplier_meta") or {}).get("added_by_request"))]


def preview_transport(ctx: dict[str, Any], itinerary: dict[str, Any], mode: str) -> list[dict[str, Any]]:
    destination = trip_destination(ctx["trip"], itinerary)
    if not destination:
        raise DomainError("I don't know where this plan goes yet. Name the city first.")
    legs = itinerary["legs"]
    first = min((l["span_start"] for l in legs), default=at_ist(ctx["trip"]["start_date"], DAY_OPENS)).astimezone(IST).date()
    last = max((l["span_start"] for l in legs), default=at_ist(ctx["trip"]["end_date"], DAY_OPENS)).astimezone(IST).date()
    if last == first:
        last = ctx["trip"]["end_date"]
    new_legs = _choose_transport({"transport_mode": mode}, ctx, destination, first, last, None, [])[1]
    if new_legs:
        travel = {int(l["leg_id"]) for l in _transport_legs_of(legs)}
        missed = next((l for l in legs if l["slot_id"] and int(l["leg_id"]) not in travel and not _while_there(l, new_legs)), None)
        if missed:
            raise ConflictError(f"Going by {MODE_LABEL.get(mode, mode).lower()} would miss '{missed['title']}'. Remove or change that ticket first.")
    return new_legs


def _windows_around(travel: list[dict[str, Any]]) -> list[Window]:
    first, last = (f(l["start"] for l in travel).astimezone(IST).date() for f in (min, max))
    homeward = min((l["start"] for l in travel if l["supplier_meta"].get("role") == "return"), default=None)
    return _day_windows(first, last, _arrival(travel, first), True, homeward)


def _while_there(leg: dict[str, Any], travel: list[dict[str, Any]]) -> bool:
    """Whether everyone has arrived before this starts and nobody has left before it ends. A late dinner is fine."""
    arrives = max((l["end"] for l in travel if l["supplier_meta"].get("role") == "outbound"), default=None)
    leaves = min((l["start"] for l in travel if l["supplier_meta"].get("role") == "return"), default=None)
    gap = timedelta(minutes=30)
    return (not arrives or leg["span_start"] >= arrives + gap) and (not leaves or leg["span_end"] <= leaves - gap)


def change_transport(trip_id: int, itinerary_id: int, mode: str) -> dict[str, Any]:
    """Swap how the group travels, and move untimed activities that no longer fit around it. `dropped` names any with no room left."""
    ctx = load_context(trip_id)
    itinerary = next((i for i in itinerary_repo.list_trip_itineraries(trip_id) if int(i["itinerary_id"]) == itinerary_id), None)
    if not itinerary:
        raise NotFoundError("Plan not found.")
    new_legs = preview_transport(ctx, itinerary, mode)
    old_ids = {int(l["leg_id"]) for l in _transport_legs_of(itinerary["legs"])}
    return _swap_travel(ctx, itinerary, old_ids, new_legs, _windows_around(new_legs) if new_legs else None, new_legs)


def use_live_flight(itinerary_id: int, leg: dict[str, Any], user_ids: list[int]) -> dict[str, Any]:
    """Put a real flight in the plan in place of the same people's estimated trip that way, and fit the rest of the plan around it."""
    found = itinerary_repo.get_itinerary(itinerary_id)
    if not found:
        raise NotFoundError("Plan not found.")
    if found["status"] == "CONFIRMED":
        raise ConflictError("This plan is already booked, so its flights can't change.")
    trip_id, role = int(found["trip_id"]), leg["supplier_meta"]["role"]
    ctx = load_context(trip_id)
    first, last = ctx["trip"]["start_date"], ctx["trip"]["end_date"]
    if not first <= leg["start"].astimezone(IST).date() <= last:
        raise DomainError(f"That flight is outside the trip ({fmt_day(first)} to {fmt_day(last)}).")

    def replaced(l: dict[str, Any]) -> bool:
        meta = l.get("supplier_meta") or {}
        if l["kind"] not in ("FLIGHT", "TRANSFER") or meta.get("added_by_request"):
            return False
        same_way = meta["role"] == role if meta.get("role") else l["span_start"].astimezone(IST).date() == leg["start"].astimezone(IST).date()
        return same_way and bool({int(p["user_id"]) for p in l["participants"]} & set(user_ids))

    out = [l for l in found["legs"] if replaced(l)]
    if any({int(p["user_id"]) for p in l["participants"]} - set(user_ids) for l in out):
        raise ConflictError("Others share the current booking for that journey. Change it on the Itinerary page first.")
    old_ids = {int(l["leg_id"]) for l in out}
    new = {**leg, "fixed": True, "user_ids": user_ids}
    others = [l for l in found["legs"] if int(l["leg_id"]) not in old_ids and (l.get("supplier_meta") or {}).get("role") in ("outbound", "return")]
    after = [new, *({"start": l["span_start"], "end": l["span_end"], "supplier_meta": l["supplier_meta"]} for l in others)]
    arrival = max((l["end"] for l in after if l["supplier_meta"]["role"] == "outbound"), default=at_ist(first, DAY_OPENS))
    leaves = min((l["start"] for l in after if l["supplier_meta"]["role"] == "return"), default=None)
    windows = _day_windows(first, last, arrival, bool(leaves), leaves)
    keep = {int(l["leg_id"]) for l in others}
    missed = next((l for l in found["legs"] if l["slot_id"] and not _while_there(l, after)), None)
    if missed:
        raise ConflictError(f"That flight would miss '{missed['title']}'. Pick another flight, or change that ticket first.")
    return _swap_travel(ctx, found, old_ids, [new], windows, after, keep)


def _swap_travel(
    ctx: dict[str, Any], itinerary: dict[str, Any], old_ids: set[int], new_legs: list[dict[str, Any]],
    around: list[Window] | None, travel: list[dict[str, Any]], keep: set[int] = frozenset(),
) -> dict[str, Any]:
    """Replace travel legs and move whatever no longer fits. `keep`: other travel, which stays as it is."""
    trip_id, itinerary_id = int(ctx["trip"]["trip_id"]), int(itinerary["itinerary_id"])
    rest = [l for l in itinerary["legs"] if int(l["leg_id"]) not in old_ids]
    windows = around if around is not None else plan_windows(ctx["trip"], rest)
    moving = [l for l in rest if around is not None and int(l["leg_id"]) not in keep and not _while_there(l, travel)]
    dropped: list[str] = []
    trace: list[dict[str, Any]] = []
    with get_pg_conn() as conn:
        with conn.cursor() as cur:
            voting_repo.reopen_after_edit(cur, itinerary_id)
            cur.execute("DELETE FROM itinerary_leg WHERE leg_id = ANY(%s)", ([*old_ids, *(int(l["leg_id"]) for l in moving)],))
            cur.execute("SELECT COALESCE(MAX(seq), 0) AS n FROM itinerary_leg WHERE itinerary_id = %s", (itinerary_id,))
            seq = cur.fetchone()["n"]
            for leg in new_legs:
                seq += 1
                if place_leg(cur, itinerary_id, seq, leg, leg["user_ids"], windows, trace) is None:
                    raise ConflictError(f"'{leg['title']}' clashes with something in the plan.")
            for l in moving:
                seq += 1
                duration = l["span_end"] - l["span_start"]
                start = _next_fit(windows, l["span_start"], duration)
                leg = {**l, "start": start, "end": start + duration, "fixed": False, "supplier_meta": l["supplier_meta"] or {}} if start else None
                if not leg or place_leg(cur, itinerary_id, seq, leg, [int(p["user_id"]) for p in l["participants"]], windows, trace) is None:
                    dropped.append(l["title"])
            _renumber(cur, itinerary_id)
        conn.commit()
    updated = next(i for i in itinerary_repo.list_trip_itineraries(trip_id) if int(i["itinerary_id"]) == itinerary_id)
    return {**updated, "dropped": dropped}
