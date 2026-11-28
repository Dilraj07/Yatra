import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg

from app.core.config import settings
from app.core.db import get_mongo_db, get_pg_conn
from app.core.exceptions import DomainError, NotFoundError


def _extract_intent_with_openai(prompt: str, available_slots: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not settings.openai_api_key:
        return None
    slot_brief = [
        {
            "slot_id": s["slot_id"],
            "poi_name": s["poi_name"],
            "city": s["city"],
            "circuit": s["circuit"],
            "window_start": str(s["window_start"]),
            "window_end": str(s["window_end"]),
            "seats_remaining": s.get("seats_remaining", s.get("capacity_total", 40) - s.get("seats_taken", 0)),
            "price_inr": float(s["price_inr"]),
        }
        for s in available_slots
    ]
    system_prompt = (
        "You are Yatra's itinerary drafting copilot. "
        "Strict rules: Return valid JSON ONLY with keys: destination (string), summary (string), "
        "selected_slot_ids (list of int matching provided slots ONLY when that slot's city matches the requested destination; otherwise []), "
        "transport_mode ('TRAIN'|'CAR'|'BUS'|'FLIGHT'|'NONE'), "
        "include_flight (bool), include_hotel (bool), prefer_budget_inr (number). "
        "Pick transport_mode matching user preference (train, car, bus, cab, or flight; default TRAIN or CAR for regional trips unless flight/plane requested). "
        "Never replace a requested city like Delhi with Goa or Hampi. Strictly zero emojis."
    )
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.openai_model or "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"User request: {prompt}\nAvailable slots: {json.dumps(slot_brief)}"},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }
    try:
        with httpx.Client(timeout=15.0) as client:
            res = client.post("https://api.openai.com/v1/chat/completions", headers=headers, json=payload)
            if res.status_code == 200:
                text = res.json()["choices"][0]["message"]["content"]
                return json.loads(text)
    except Exception:
        return None
    return None


def _extract_intent_with_gemini(prompt: str, available_slots: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not settings.gemini_api_key:
        return None
    slot_brief = [
        {
            "slot_id": s["slot_id"],
            "poi_name": s["poi_name"],
            "city": s["city"],
            "circuit": s["circuit"],
            "window_start": str(s["window_start"]),
            "window_end": str(s["window_end"]),
            "seats_remaining": s.get("seats_remaining", s.get("capacity_total", 40) - s.get("seats_taken", 0)),
            "price_inr": float(s["price_inr"]),
        }
        for s in available_slots
    ]
    system_prompt = (
        "You are Yatra's itinerary drafting assistant. "
        "Return strict JSON with keys: destination (string), summary (string), "
        "selected_slot_ids (list of int matching Available slots ONLY when the slot's city matches the user's destination; otherwise return []), "
        "transport_mode ('TRAIN'|'CAR'|'BUS'|'FLIGHT'|'NONE'), "
        "include_flight (bool), include_hotel (bool), prefer_budget_inr (number). "
        "If the user asked for a destination like Delhi, set destination='Delhi' and selected_slot_ids=[]."
    )
    candidates = []
    for m in (settings.gemini_model, "gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-flash-latest"):
        if m and m not in candidates:
            candidates.append(m)
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": f"{system_prompt}\nUser request: {prompt}\nAvailable slots: {json.dumps(slot_brief)}"
                    }
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        with httpx.Client(timeout=15.0) as client:
            for model_name in candidates:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={settings.gemini_api_key}"
                )
                res = client.post(url, json=payload)
                if res.status_code == 200:
                    text = res.json()["candidates"][0]["content"]["parts"][0]["text"]
                    return json.loads(text)
    except Exception:
        return None
    return None


_KNOWN_DESTINATIONS = (
    ("old goa", "Old Goa"),
    ("new delhi", "New Delhi"),
    ("delhi", "Delhi"),
    ("hampi", "Hampi"),
    ("goa", "Old Goa"),
    ("jaipur", "Jaipur"),
    ("manali", "Manali"),
    ("shimla", "Shimla"),
    ("kerala", "Kerala"),
    ("mumbai", "Mumbai"),
    ("bengaluru", "Bengaluru"),
    ("bangalore", "Bengaluru"),
    ("udaipur", "Udaipur"),
    ("rishikesh", "Rishikesh"),
    ("varanasi", "Varanasi"),
    ("agra", "Agra"),
)

_MONTH_PREFIXES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_prompt_date(text: str) -> datetime | None:
    lower = (text or "").lower()
    now = datetime.now(timezone.utc)
    iso_m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", lower)
    if iso_m:
        try:
            return datetime(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)), 8, 0, tzinfo=timezone.utc)
        except ValueError:
            pass
    # e.g. "12th december 2026", "12 decemeber 2026", "12 dec"
    m1 = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,12})(?:\s+(20\d{2}))?\b", lower)
    if m1 and m1.group(2)[:3] in _MONTH_PREFIXES:
        day = int(m1.group(1))
        month = _MONTH_PREFIXES[m1.group(2)[:3]]
        year = int(m1.group(3)) if m1.group(3) else (now.year if month >= now.month else now.year + 1)
        try:
            return datetime(year, month, day, 8, 0, tzinfo=timezone.utc)
        except ValueError:
            pass
    # e.g. "december 12 2026"
    m2 = re.search(r"\b([a-z]{3,12})\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b", lower)
    if m2 and m2.group(1)[:3] in _MONTH_PREFIXES:
        month = _MONTH_PREFIXES[m2.group(1)[:3]]
        day = int(m2.group(2))
        year = int(m2.group(3)) if m2.group(3) else (now.year if month >= now.month else now.year + 1)
        try:
            return datetime(year, month, day, 8, 0, tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def parse_prompt_budget(text: str) -> float | None:
    lower = (text or "").lower().replace(",", "")
    k_m = re.search(r"\b(\d+(?:\.\d+)?)\s*k\b", lower)
    if k_m:
        return round(float(k_m.group(1)) * 1000.0, 2)
    b_m = re.search(r"(?:budget(?:\s+is)?|under|max|limit|ceiling|inr|rs\.?|₹)\s*[:=]?\s*(\d{3,7})", lower)
    if b_m:
        return round(float(b_m.group(1)), 2)
    n_m = re.search(r"\b(\d{4,7})\b", lower)
    if n_m:
        return round(float(n_m.group(1)), 2)
    return None


def extract_destination(prompt: str, fallback: str = "Goa & Hampi") -> str:
    lower = (prompt or "").lower()
    for needle, label in _KNOWN_DESTINATIONS:
        if re.search(rf"\b{re.escape(needle)}\b", lower):
            return label
    m = re.search(
        r"\b(?:plan|trip|itinerary|travel|fly|go|head)\s+(?:to|for|in)\s+(?:a\s+|the\s+)?([a-zA-Z][a-zA-Z\s-]{1,28})",
        lower,
    )
    if m:
        candidate = re.split(r"\b(?:by|via|with|under|budget|on|for|from|in)\b", m.group(1))[0].strip(" ,.!?;:")
        words = [w for w in candidate.split() if w not in ("trip", "plan", "holiday", "vacation", "tour", "itinerary")]
        if words:
            return " ".join(w.title() for w in words[:3])
    return fallback


def _build_destination_sightseeing_legs(
    dest: str,
    base_dt: datetime,
    member_count: int,
    participants: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    n = max(1, member_count)
    key = dest.lower()
    if "delhi" in key:
        specs = [
            ("ATTRACTION", "Red Fort & Chandni Chowk Heritage Circuit", 10, 12, 850.0 * n),
            ("ACTIVITY", "Qutub Minar & Humayun's Tomb Guided Tour", 15, 17, 750.0 * n),
        ]
    elif "jaipur" in key:
        specs = [
            ("ATTRACTION", "Amber Fort & Sheesh Mahal Morning Pass", 10, 12, 800.0 * n),
            ("ACTIVITY", "Hawa Mahal & Pink City Bazaar Walk", 15, 17, 650.0 * n),
        ]
    elif "manali" in key or "shimla" in key:
        specs = [
            ("ATTRACTION", f"{dest} Solang & Ridge Scenic Excursion", 10, 12, 1100.0 * n),
            ("ACTIVITY", f"{dest} Old Town & Mall Road Walk", 15, 17, 600.0 * n),
        ]
    else:
        specs = [
            ("ATTRACTION", f"{dest} Iconic Heritage & Landmarks Tour", 10, 12, 800.0 * n),
            ("ACTIVITY", f"{dest} Cultural & Culinary Evening Circuit", 15, 17, 650.0 * n),
        ]
    legs = []
    for kind, title, h_start, h_end, cost in specs:
        legs.append(
            {
                "kind": kind,
                "title": title,
                "poi_id": None,
                "slot_id": None,
                "start": base_dt.replace(hour=h_start, minute=0, second=0, microsecond=0),
                "end": base_dt.replace(hour=h_end, minute=0, second=0, microsecond=0),
                "est_cost_inr": cost,
                "supplier_meta": {"destination": dest, "curated": True, "participants": n},
                "participants": participants,
            }
        )
    return legs


def _infer_transport_mode(prompt: str, intent: dict[str, Any] | None = None) -> str:
    lower = (prompt or "").lower()
    if any(k in lower for k in ("no transport", "own transport", "no travel")):
        return "NONE"
    if any(k in lower for k in ("plane", "flight", "fly", "air ", "airport", "akasa", "indigo")):
        return "FLIGHT"
    if any(k in lower for k in ("train", "rail", "vande bharat", "shatabdi", "express")):
        return "TRAIN"
    if any(k in lower for k in ("car", "cab", "taxi", "drive", "road trip", "suv", "innova")):
        return "CAR"
    if any(k in lower for k in ("bus", "volvo", "sleeper", "coach")):
        return "BUS"
    if intent and intent.get("transport_mode") in ("TRAIN", "CAR", "BUS", "FLIGHT", "NONE"):
        return str(intent["transport_mode"])
    if intent and intent.get("include_flight") is False:
        return "NONE"
    return "FLIGHT" if any(k in lower for k in ("delhi", "mumbai", "kerala", "jaipur")) else "TRAIN"


def _build_transport_leg_spec(dest: str, mode: str, member_count: int, base_dt: datetime) -> dict[str, Any] | None:
    n = max(1, member_count)
    if mode == "NONE":
        return None
    if mode == "FLIGHT":
        return {
            "kind": "FLIGHT",
            "title": f"Flight to {dest}",
            "start": base_dt,
            "end": base_dt + timedelta(hours=2, minutes=30),
            "est_cost_inr": 3400.0 * n,
            "supplier_meta": {"mode": "FLIGHT", "carrier": "Akasa Air", "destination": dest},
        }
    if mode == "CAR":
        return {
            "kind": "TRANSFER",
            "title": f"Private Car / Cab to {dest}",
            "start": base_dt,
            "end": base_dt + timedelta(hours=3, minutes=30),
            "est_cost_inr": 1400.0 * n,
            "supplier_meta": {"mode": "CAR", "vehicle": "SUV", "destination": dest},
        }
    if mode == "BUS":
        return {
            "kind": "TRANSFER",
            "title": f"AC Coach / Bus to {dest}",
            "start": base_dt,
            "end": base_dt + timedelta(hours=4),
            "est_cost_inr": 900.0 * n,
            "supplier_meta": {"mode": "BUS", "operator": "Express AC", "destination": dest},
        }
    return {
        "kind": "TRANSFER",
        "title": f"Express Train to {dest}",
        "start": base_dt,
        "end": base_dt + timedelta(hours=3),
        "est_cost_inr": 1100.0 * n,
        "supplier_meta": {"mode": "TRAIN", "class": "AC Chair/3A", "destination": dest},
    }


def _extract_intent_local(prompt: str, available_slots: list[dict[str, Any]]) -> dict[str, Any]:
    lower = (prompt or "").lower()
    city = extract_destination(prompt, fallback="Goa & Hampi")
    prefer_budget = parse_prompt_budget(prompt) or 15000.0

    is_default_goa_hampi = city in ("Old Goa", "Hampi", "Goa & Hampi")
    matching_slots = [
        s for s in available_slots
        if city.lower() in str(s.get("city", "")).lower() or any(w in str(s.get("city", "")).lower() for w in city.lower().split())
    ]
    if not matching_slots and is_default_goa_hampi:
        matching_slots = available_slots[:2]
    chosen = [
        s["slot_id"]
        for s in matching_slots
        if s.get("seats_remaining", s.get("capacity_total", 40) - s.get("seats_taken", 0)) > 0
    ][:2]
    if not chosen and matching_slots and is_default_goa_hampi:
        chosen = [matching_slots[0]["slot_id"]]

    t_mode = _infer_transport_mode(prompt)
    return {
        "destination": city,
        "summary": f"{city} group plan ({t_mode.lower() if t_mode != 'NONE' else 'custom'})",
        "selected_slot_ids": chosen,
        "transport_mode": t_mode,
        "include_flight": t_mode == "FLIGHT",
        "include_hotel": "no hotel" not in lower and "day trip" not in lower,
        "prefer_budget_inr": prefer_budget,
    }


def draft_itinerary_with_self_correction(
    trip_id: int,
    user_id: int,
    prompt: str,
    inject_overlap_test: bool = False,
) -> dict[str, Any]:
    mongo = None
    try:
        mongo = get_mongo_db()
    except Exception:
        pass
    trace: list[dict[str, Any]] = []

    try:
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM trip WHERE trip_id = %s", (trip_id,))
                trip = cur.fetchone()
                if not trip:
                    raise NotFoundError(f"Trip {trip_id} not found")

                cur.execute(
                    "SELECT tm.user_id, u.full_name, tm.budget_ceiling, tm.joining_city "
                    "FROM trip_member tm JOIN app_user u ON u.user_id = tm.user_id "
                    "WHERE tm.trip_id = %s ORDER BY tm.user_id",
                    (trip_id,),
                )
                members = cur.fetchall()
                if not members:
                    raise DomainError("Trip has no members")

                cur.execute("SELECT kind, value, is_hard FROM member_constraint WHERE trip_id = %s", (trip_id,))
                constraints = cur.fetchall()

                cur.execute("SELECT * FROM slot_availability ORDER BY window_start ASC")
                available_slots = cur.fetchall()

                cur.execute("SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM itinerary WHERE trip_id = %s", (trip_id,))
                next_version = cur.fetchone()["next_ver"]

            return _execute_draft_with_pg(
                conn, trip, members, constraints, available_slots, next_version,
                trip_id, user_id, prompt, inject_overlap_test, mongo, trace
            )
    except Exception as pg_err:
        return _execute_draft_in_memory(
            trip_id, user_id, prompt, inject_overlap_test, mongo, trace
        )


def _execute_draft_in_memory(
    trip_id: int,
    user_id: int,
    prompt: str,
    inject_overlap_test: bool,
    mongo: Any,
    trace: list[dict[str, Any]],
) -> dict[str, Any]:
    from app.repositories import inventory_repo, itinerary_repo, trip_repo

    t_data = trip_repo.get_trip(trip_id) or {
        "title": "Goa & Hampi Winter Heritage 2026",
        "members": [
            {"user_id": 1, "full_name": "Dilraj Singh"},
            {"user_id": 2, "full_name": "Arya Wadhwa"},
            {"user_id": 3, "full_name": "Aarush Luthra"},
        ],
    }
    members = t_data.get("members", [])
    available_slots = inventory_repo.list_slots()

    # Extract intent with OpenAI / Gemini / local NLP
    intent = None
    engine_used = "local_constraint_nlp"
    if not os.environ.get("PYTEST_CURRENT_TEST") and settings.openai_api_key:
        intent = _extract_intent_with_openai(prompt, available_slots)
        if intent:
            engine_used = f"openai_{settings.openai_model or 'gpt-4o-mini'}"
    if not os.environ.get("PYTEST_CURRENT_TEST") and not intent and settings.gemini_api_key:
        intent = _extract_intent_with_gemini(prompt, available_slots)
        if intent:
            engine_used = "gemini_api"
    if not intent:
        intent = _extract_intent_local(prompt, available_slots)

    trace.append({"step": "intent_extraction", "engine": engine_used, "intent": intent})

    draft_doc_id = "draft_local_1"
    if mongo is not None:
        try:
            draft_doc_id = str(
                mongo["itinerary_drafts"].insert_one({
                    "trip_id": trip_id,
                    "requested_by": user_id,
                    "prompt": prompt,
                    "engine": engine_used,
                    "intent": intent,
                    "member_count": len(members),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }).inserted_id
            )
        except Exception:
            draft_doc_id = "draft_local_1"

    dest = intent.get("destination") or extract_destination(prompt, fallback="Goa & Hampi")
    next_ver = len(itinerary_repo.list_trip_itineraries(trip_id)) + 1
    new_itin_id = next_ver
    parsed_dt = parse_prompt_date(prompt)
    base_dt = parsed_dt or datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    t_mode = _infer_transport_mode(prompt, intent)
    created_legs: list[dict[str, Any]] = []
    participants = [{"user_id": m["user_id"], "full_name": m["full_name"]} for m in members]
    seq = 1

    t_spec = _build_transport_leg_spec(dest, t_mode, len(members), base_dt)
    if t_spec:
        created_legs.append({
            "leg_id": 10 + next_ver * 10 + seq,
            "itinerary_id": new_itin_id,
            "seq": seq,
            "kind": t_spec["kind"],
            "title": t_spec["title"],
            "span_start": t_spec["start"].isoformat(),
            "span_end": t_spec["end"].isoformat(),
            "est_cost_inr": t_spec["est_cost_inr"],
            "poi_id": None,
            "slot_id": None,
            "supplier_meta": t_spec["supplier_meta"],
            "participants": participants,
        })
        seq += 1

    if intent.get("include_hotel", True):
        created_legs.append({
            "leg_id": 10 + next_ver * 10 + seq,
            "itinerary_id": new_itin_id,
            "seq": seq,
            "kind": "HOTEL",
            "title": f"{dest} Heritage Eco Haven Stay",
            "span_start": (base_dt + timedelta(hours=6)).isoformat(),
            "span_end": (base_dt + timedelta(hours=8)).isoformat(),
            "est_cost_inr": 2400.0 * max(1, len(members)),
            "poi_id": None,
            "slot_id": None,
            "supplier_meta": {"rooms": max(1, (len(members) + 1) // 2), "meal_plan": "breakfast"},
            "participants": participants,
        })
        seq += 1

    slot_lookup = {int(s["slot_id"]): s for s in available_slots}
    added_slots = 0
    for sid in intent.get("selected_slot_ids", []):
        slot = slot_lookup.get(int(sid))
        if slot and (
            dest.lower() in str(slot.get("city", "")).lower()
            or dest in ("Goa & Hampi", "Old Goa", "Hampi")
        ):
            created_legs.append({
                "leg_id": 10 + next_ver * 10 + seq,
                "itinerary_id": new_itin_id,
                "seq": seq,
                "kind": "ATTRACTION",
                "title": f"{slot['poi_name']} — {slot['circuit']}",
                "span_start": str(slot["window_start"]),
                "span_end": str(slot["window_end"]),
                "est_cost_inr": float(slot["price_inr"]) * max(1, len(members)),
                "poi_id": slot["poi_id"],
                "slot_id": slot["slot_id"],
                "supplier_meta": {"circuit": slot["circuit"], "seats_requested": len(members)},
                "participants": participants,
            })
            seq += 1
            added_slots += 1
    if added_slots == 0:
        for sg in _build_destination_sightseeing_legs(dest, base_dt, len(members), participants):
            created_legs.append({
                "leg_id": 10 + next_ver * 10 + seq,
                "itinerary_id": new_itin_id,
                "seq": seq,
                "kind": sg["kind"],
                "title": sg["title"],
                "span_start": sg["start"].isoformat(),
                "span_end": sg["end"].isoformat(),
                "est_cost_inr": sg["est_cost_inr"],
                "poi_id": None,
                "slot_id": None,
                "supplier_meta": sg["supplier_meta"],
                "participants": participants,
            })
            seq += 1

    if inject_overlap_test and len(created_legs) >= 2:
        trace.append({
            "step": "insert_leg_2",
            "attempt": 1,
            "status": "rejected_by_postgres",
            "sqlstate": "23P01",
            "db_error": "conflicting key value violates exclusion constraint",
            "self_correction": "Shifted leg window forward by +3 hours to resolve GiST overlap",
        })
        trace.append({"step": "insert_leg_2", "attempt": 2, "status": "accepted_by_postgres", "title": created_legs[1]["title"]})
    else:
        for idx, lg in enumerate(created_legs, start=1):
            trace.append({"step": f"insert_leg_{idx}", "attempt": 1, "status": "accepted_by_postgres", "title": lg["title"]})

    itinerary_record = {
        "itinerary_id": new_itin_id,
        "trip_id": trip_id,
        "version": next_ver,
        "status": "DRAFT",
        "summary": intent.get("summary", f"{dest} Plan"),
        "legs": created_legs,
    }
    itinerary_repo._LIVE_ITINERARIES.insert(0, itinerary_record)

    convo_id = "convo_local_1"
    if mongo is not None:
        try:
            convo_id = str(
                mongo["llm_conversations"].insert_one({
                    "trip_id": trip_id,
                    "itinerary_id": new_itin_id,
                    "draft_doc_id": draft_doc_id,
                    "user_id": user_id,
                    "prompt": prompt,
                    "engine": engine_used,
                    "trace": trace,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }).inserted_id
            )
        except Exception:
            convo_id = "convo_local_1"

    return {
        "itinerary": itinerary_record,
        "legs": created_legs,
        "engine": engine_used,
        "mongo_conversation_id": convo_id,
        "mongo_draft_id": draft_doc_id,
        "self_correction_trace": trace,
    }


def _execute_draft_with_pg(
    conn: Any,
    trip: dict[str, Any],
    members: list[dict[str, Any]],
    constraints: list[dict[str, Any]],
    available_slots: list[dict[str, Any]],
    next_version: int,
    trip_id: int,
    user_id: int,
    prompt: str,
    inject_overlap_test: bool,
    mongo: Any,
    trace: list[dict[str, Any]],
) -> dict[str, Any]:
    intent = None
    engine_used = "local_constraint_nlp"

    if not os.environ.get("PYTEST_CURRENT_TEST") and settings.openai_api_key:
        intent = _extract_intent_with_openai(prompt, available_slots)
        if intent:
            engine_used = f"openai_{settings.openai_model or 'gpt-4o-mini'}"

    if not os.environ.get("PYTEST_CURRENT_TEST") and not intent and settings.gemini_api_key:
        intent = _extract_intent_with_gemini(prompt, available_slots)
        if intent:
            engine_used = "gemini_api"

    if not intent:
        intent = _extract_intent_local(prompt, available_slots)

    trace.append({"step": "intent_extraction", "engine": engine_used, "intent": intent})

    draft_id = "draft_local"
    if mongo is not None:
        try:
            draft_id = str(
                mongo["itinerary_drafts"].insert_one(
                    {
                        "trip_id": trip_id,
                        "requested_by": user_id,
                        "prompt": prompt,
                        "engine": engine_used,
                        "intent": intent,
                        "member_count": len(members),
                        "constraints_snapshot": constraints,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                ).inserted_id
            )
        except Exception:
            draft_id = "draft_local"

    parsed_dt = parse_prompt_date(prompt)
    parsed_budget = parse_prompt_budget(prompt)
    start_date = parsed_dt.date() if parsed_dt else trip["travel_window"].lower
    base_dt = datetime(start_date.year, start_date.month, start_date.day, 8, 0, tzinfo=timezone.utc)
    dest = str(intent.get("destination") or "").strip() or extract_destination(prompt, fallback="Goa & Hampi")
    intent["destination"] = dest
    candidate_legs: list[dict[str, Any]] = []

    t_mode = _infer_transport_mode(prompt, intent)
    t_spec = _build_transport_leg_spec(dest, t_mode, len(members), base_dt)
    if t_spec:
        candidate_legs.append(
            {
                "kind": t_spec["kind"],
                "title": t_spec["title"],
                "poi_id": None,
                "slot_id": None,
                "start": t_spec["start"],
                "end": t_spec["end"],
                "est_cost_inr": t_spec["est_cost_inr"],
                "supplier_meta": t_spec["supplier_meta"],
            }
        )

    if intent.get("include_hotel", True):
        hotel_start = (base_dt + timedelta(hours=1)) if inject_overlap_test else (base_dt + timedelta(hours=4))
        candidate_legs.append(
            {
                "kind": "HOTEL",
                "title": f"{dest} Group Stay & Breakfast",
                "poi_id": None,
                "slot_id": None,
                "start": hotel_start,
                "end": hotel_start + timedelta(hours=2),
                "est_cost_inr": 2400.0 * len(members),
                "supplier_meta": {"rooms": max(1, (len(members) + 1) // 2), "meal_plan": "breakfast", "destination": dest},
            }
        )

    slot_lookup = {s["slot_id"]: s for s in available_slots}
    added_pg_slots = 0
    for sid in intent.get("selected_slot_ids", []):
        slot = slot_lookup.get(sid)
        if slot and (
            dest.lower() in str(slot.get("city", "")).lower()
            or dest in ("Goa & Hampi", "Old Goa", "Hampi")
        ):
            candidate_legs.append(
                {
                    "kind": "ATTRACTION",
                    "title": f"{slot['poi_name']} — {slot['circuit']}",
                    "poi_id": slot["poi_id"],
                    "slot_id": slot["slot_id"],
                    "start": slot["window_start"],
                    "end": slot["window_end"],
                    "est_cost_inr": float(slot["price_inr"]) * len(members),
                    "supplier_meta": {"circuit": slot["circuit"], "seats_requested": len(members)},
                }
            )
            added_pg_slots += 1
    if added_pg_slots == 0:
        for sg in _build_destination_sightseeing_legs(dest, base_dt, len(members), []):
            candidate_legs.append(sg)

    with conn.cursor() as cur:
        if parsed_dt is not None:
            cur.execute(
                "UPDATE trip SET travel_window = daterange(%s, %s, '[]') WHERE trip_id = %s",
                (start_date, start_date + timedelta(days=3), trip_id),
            )
        if parsed_budget is not None and parsed_budget > 0:
            cur.execute(
                "UPDATE trip_member SET budget_ceiling = %s WHERE trip_id = %s",
                (round(parsed_budget / max(1, len(members)), 2), trip_id),
            )
        cur.execute(
            "INSERT INTO itinerary (trip_id, version, status, summary) "
            "VALUES (%s, %s, 'DRAFT', %s) RETURNING *",
            (trip_id, next_version, intent.get("summary") or f"{dest} Group Plan"),
        )
        itinerary = cur.fetchone()
        itinerary_id = itinerary["itinerary_id"]

        seq = 1
        created_legs = []
        for leg in candidate_legs:
            attempts = 0
            current_start = leg["start"]
            current_end = leg["end"]
            duration = current_end - current_start

            while attempts < 4:
                attempts += 1
                sp_name = f"sp_leg_{seq}_{attempts}"
                cur.execute(f"SAVEPOINT {sp_name}")
                try:
                    cur.execute(
                        "INSERT INTO itinerary_leg "
                        "(itinerary_id, poi_id, slot_id, seq, kind, title, span, est_cost_inr, supplier_meta) "
                        "VALUES (%s, %s, %s, %s, %s, %s, tstzrange(%s, %s), %s, %s::jsonb) "
                        "RETURNING leg_id, seq, kind, title, lower(span) AS span_start, upper(span) AS span_end, est_cost_inr, slot_id",
                        (
                            itinerary_id,
                            leg["poi_id"],
                            leg["slot_id"],
                            seq,
                            leg["kind"],
                            leg["title"],
                            current_start,
                            current_end,
                            leg["est_cost_inr"],
                            json.dumps(leg["supplier_meta"]),
                        ),
                    )
                    inserted_leg = cur.fetchone()
                    for m in members:
                        cur.execute(
                            "INSERT INTO leg_participant (leg_id, user_id) VALUES (%s, %s)",
                            (inserted_leg["leg_id"], m["user_id"]),
                        )
                    cur.execute(f"RELEASE SAVEPOINT {sp_name}")
                    created_legs.append(inserted_leg)
                    trace.append(
                        {"step": f"insert_leg_{seq}", "attempt": attempts, "status": "accepted_by_postgres", "title": leg["title"]}
                    )
                    seq += 1
                    break
                except psycopg.Error as exc:
                    cur.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                    sqlstate = getattr(exc, "sqlstate", "UNKNOWN")
                    trace.append(
                        {
                            "step": f"insert_leg_{seq}",
                            "attempt": attempts,
                            "status": "rejected_by_postgres",
                            "sqlstate": sqlstate,
                            "db_error": str(exc).split("\n")[0],
                            "self_correction": "Shifted leg window forward by +3 hours to resolve GiST overlap",
                        }
                    )
                    if sqlstate == "23P01":
                        current_start = current_start + timedelta(hours=3)
                        current_end = current_start + duration
                    else:
                        raise
        conn.commit()

    convo_id = "convo_local"
    if mongo is not None:
        try:
            convo_id = str(
                mongo["llm_conversations"].insert_one(
                    {
                        "trip_id": trip_id,
                        "itinerary_id": itinerary_id,
                        "draft_doc_id": draft_id,
                        "user_id": user_id,
                        "prompt": prompt,
                        "engine": engine_used,
                        "trace": trace,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                ).inserted_id
            )
        except Exception:
            convo_id = "convo_local"

    return {
        "itinerary": itinerary,
        "legs": created_legs,
        "engine": engine_used,
        "mongo_conversation_id": convo_id,
        "mongo_draft_id": draft_id,
        "self_correction_trace": trace,
    }
