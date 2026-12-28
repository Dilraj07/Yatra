import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import psycopg

from app.core.config import settings
from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.repositories import (
    chat_plan_repo,
    chat_repo,
    chat_task_repo,
    inventory_repo,
    itinerary_repo,
    trip_repo,
    voting_repo,
)
from app.services import ai_planner, chat_permission_service

logger = logging.getLogger("yatra.chat_plan_agent")


def _strip_emojis(text: str) -> str:
    return re.sub(r"[\U00010000-\U0010ffff\u2600-\u27BF]", "", text or "").strip()


def _fmt_dt(val: Any) -> str:
    if not val:
        return "TBD"
    if isinstance(val, str):
        try:
            val = datetime.fromisoformat(val.replace("Z", "+00:00"))
        except Exception:
            return val[:16]
    if isinstance(val, datetime):
        return val.strftime("%d %b %H:%M")
    return str(val)[:16]


def _parse_iso_dt(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _parse_time_hint(text: str, base_dt: datetime | None = None) -> tuple[Optional[datetime], Optional[datetime]]:
    lower = text.lower()
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", lower)
    if not m:
        return None, None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = m.group(3)
    if ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None, None
    ref = base_dt or (datetime.now(timezone.utc) + timedelta(days=1))
    start = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return start, start + timedelta(hours=2)


def _match_leg(text: str, legs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not legs:
        return None
    lower = text.lower()
    # Direct leg number / seq reference (handles "leg 12", "leg #12", "#12")
    m_seq = re.search(r"(?:\bleg\s*#?|\bstep\s*#?|#)\s*(\d+)\b", lower)
    if m_seq:
        num = int(m_seq.group(1))
        for l in legs:
            if int(l.get("leg_id") or 0) == num or int(l.get("seq") or 0) == num:
                return l

    # Keyword match on kind or title tokens
    kind_hints = {
        "flight": "FLIGHT",
        "hotel": "HOTEL",
        "stay": "HOTEL",
        "resort": "HOTEL",
        "train": "TRANSFER",
        "car": "TRANSFER",
        "cab": "TRANSFER",
        "bus": "TRANSFER",
        "transfer": "TRANSFER",
    }
    for kw, kind in kind_hints.items():
        if kw in lower:
            match = next((l for l in legs if l.get("kind") == kind), None)
            if match:
                return match

    best: tuple[int, Optional[dict[str, Any]]] = (0, None)
    tokens = [t for t in re.findall(r"[a-z0-9]{3,}", lower) if t not in {"remove", "delete", "drop", "move", "shift", "reschedule", "spot", "plan", "from", "the", "this", "copilot", "agent"}]
    for l in legs:
        title_l = str(l.get("title") or "").lower()
        score = sum(1 for t in tokens if t in title_l)
        if score > best[0]:
            best = (score, l)
    return best[1]


def _match_hold(text: str, holds: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    active = [h for h in holds if h.get("state") == "HELD"]
    if not active:
        return None
    lower = text.lower()
    m = re.search(r"#?(\d+)", lower)
    if m:
        hid = int(m.group(1))
        found = next((h for h in active if int(h["hold_id"]) == hid), None)
        if found:
            return found
    for h in active:
        poi_l = str(h.get("poi_name") or "").lower()
        if any(w in lower for w in poi_l.split() if len(w) >= 4):
            return h
    return active[0]


def _detect_plan_intent_local(
    *,
    text: str,
    snapshot: dict[str, Any],
    explicit_invoke: bool,
) -> Optional[dict[str, Any]]:
    lower = text.lower().strip()
    has_plan_trigger = explicit_invoke or ai_planner.parse_prompt_date(text) is not None or any(
        k in lower
        for k in (
            "full trip",
            "trip plan",
            "itinerary",
            "draft a plan",
            "plan a ",
            "plan to ",
            "trip to ",
            "plan our ",
            "make a plan",
            "make plan",
            "plan cost",
            "add spot",
            "add place",
            "add to plan",
            "remove from plan",
            "drop from plan",
            "reschedule",
            "hold ticket",
            "reserve ticket",
            "book ticket",
            "release ticket",
            "cancel ticket",
            "send for approval",
            "group approval",
            "start vote",
            "vote on plan",
            "finalize plan",
            "confirm plan",
            "approve the plan",
            "approve plan",
            "reject the plan",
            "reject plan",
            "plan status",
        )
    )
    if not has_plan_trigger:
        return None

    active_itin = snapshot.get("active_itinerary")
    legs = (active_itin or {}).get("legs") or []
    holds = snapshot.get("holds") or []
    member_count = max(1, int(snapshot.get("member_count") or 1))

    # 1. Vote / Acceptance intents
    if any(k in lower for k in ("send for approval", "group approval", "start vote", "put for vote", "propose plan", "vote on plan")):
        return {"intent": "START_APPROVAL"}

    if any(k in lower for k in ("finalize plan", "confirm plan", "lock plan", "lock approval")):
        return {"intent": "FINALIZE_APPROVAL"}

    if re.search(r"\b(?:approve|accept)\b.*\bplan\b", lower) or lower in ("approve", "i approve", "yes approve"):
        return {"intent": "CAST_VOTE", "choice": "APPROVE"}

    if re.search(r"\b(?:reject|decline)\b.*\bplan\b", lower) or lower in ("reject", "i reject"):
        return {"intent": "CAST_VOTE", "choice": "REJECT"}

    # 2. Full trip plan generation or transport change ("by plane", "via plane", "switch to flight")
    if any(
        k in lower
        for k in (
            "full trip",
            "full plan",
            "plan a ",
            "plan to ",
            "trip to ",
            "plan our ",
            "draft plan",
            "draft a plan",
            "generate plan",
            "create itinerary",
            "make a plan",
            "make plan",
        )
    ):
        return {"intent": "DRAFT_FULL_PLAN", "prompt": text}

    t_mode_match = None
    if any(k in lower for k in ("plane", "flight", "fly", "air ")):
        t_mode_match = "FLIGHT"
    elif any(k in lower for k in ("train", "rail", "vande bharat", "shatabdi")):
        t_mode_match = "TRAIN"
    elif any(k in lower for k in ("car", "cab", "taxi", "drive", "suv", "road")):
        t_mode_match = "CAR"
    elif any(k in lower for k in ("bus", "volvo", "coach")):
        t_mode_match = "BUS"

    if t_mode_match and any(k in lower for k in ("by ", "via ", "switch", "change", "use ", "instead", "make it", "prefer", "travel")):
        return {"intent": "CHANGE_TRANSPORT", "transport_mode": t_mode_match}

    parsed_date = ai_planner.parse_prompt_date(text)
    parsed_budget = ai_planner.parse_prompt_budget(text)
    if (parsed_date is not None or (parsed_budget is not None and any(k in lower for k in ("budget", "ceiling", "under", "limit", "inr", "rs", "₹")))) and not any(
        k in lower for k in ("plan status", "plan cost", "status", "readiness")
    ):
        if active_itin:
            return {
                "intent": "UPDATE_PLAN_DETAILS",
                "parsed_date": parsed_date,
                "parsed_budget": parsed_budget,
                "transport_mode": t_mode_match,
                "prompt": text,
            }
        return {"intent": "DRAFT_FULL_PLAN", "prompt": text}

    # 3. Release ticket hold
    if any(k in lower for k in ("release ticket", "cancel ticket", "release hold", "cancel hold")):
        hold = _match_hold(text, holds)
        return {"intent": "RELEASE_TICKETS", "hold": hold}

    # 4. Add spot / place / transport / stay (check before pure HOLD_TICKETS so "add X and hold tickets" adds spot + holds)
    if any(k in lower for k in ("add ", "visit ", "include ", "schedule ")) and (
        explicit_invoke
        or any(k in lower for k in ("plan", "spot", "place", "itinerary", "temple", "chariot", "fort", "basilica", "beach", "train", "car", "cab", "bus", "hotel", "stay", "visit"))
    ):
        pois = inventory_repo.search_pois_and_slots(text, min_seats=1)
        return {"intent": "ADD_SPOT", "poi_match": pois[0] if pois else None, "hold_tickets": "ticket" in lower or "seat" in lower or bool(pois and pois[0].get("available_slots"))}

    # 5. Hold / book tickets for an existing spot
    if any(k in lower for k in ("hold ticket", "reserve ticket", "book ticket", "hold seat", "tickets for", "pass for")):
        seats_m = re.search(r"\b(\d+)\s*(?:ticket|tickets|seat|seats|pass|passes)\b", lower)
        seats = int(seats_m.group(1)) if seats_m else member_count
        pois = inventory_repo.search_pois_and_slots(text, min_seats=1)
        return {"intent": "HOLD_TICKETS", "seats": seats, "poi_match": pois[0] if pois else None}

    # 6. Remove spot / leg
    if any(k in lower for k in ("remove ", "delete ", "drop ")) and any(k in lower for k in ("plan", "spot", "leg", "itinerary", "flight", "hotel", "train", "car", "temple", "chariot", "fort", "basilica")):
        leg = _match_leg(text, legs)
        return {"intent": "REMOVE_SPOT", "leg": leg}

    # 7. Reschedule spot / leg
    if any(k in lower for k in ("reschedule", "move ", "shift ")):
        leg = _match_leg(text, legs)
        return {"intent": "RESCHEDULE_SPOT", "leg": leg}

    # 8. Plan status / readiness check
    if any(k in lower for k in ("plan status", "plan cost", "status", "readiness", "summary", "check plan", "next step", "what's left", "whats left", "missing")):
        return {"intent": "PLAN_STATUS"}

    return None


def _detect_plan_intent_llm(
    *,
    text: str,
    snapshot: dict[str, Any],
) -> Optional[dict[str, Any]]:
    if os.environ.get("PYTEST_CURRENT_TEST") or not (settings.openai_api_key or settings.gemini_api_key):
        return None
    pois = inventory_repo.search_pois_and_slots("", min_seats=1)
    poi_brief = [
        {
            "poi_id": p["poi_id"],
            "name": p["name"],
            "city": p["city"],
            "slots": [
                {"slot_id": s["slot_id"], "circuit": s["circuit"], "price_inr": float(s["price_inr"]), "seats_remaining": s["seats_remaining"]}
                for s in p.get("available_slots", [])[:2]
            ],
        }
        for p in pois[:8]
    ]
    active = snapshot.get("active_itinerary") or {}
    legs_brief = [
        {"leg_id": l.get("leg_id"), "seq": l.get("seq"), "kind": l.get("kind"), "title": l.get("title")}
        for l in (active.get("legs") or [])[:8]
    ]
    sys_prompt = (
        "You are Yatra Copilot's trip plan router. Return strict JSON ONLY.\n"
        "Allowed intents: 'DRAFT_FULL_PLAN'|'ADD_SPOT'|'REMOVE_SPOT'|'RESCHEDULE_SPOT'|'HOLD_TICKETS'|'RELEASE_TICKETS'|'START_APPROVAL'|'CAST_VOTE'|'FINALIZE_APPROVAL'|'PLAN_STATUS'|'NONE'.\n"
        "Keys: intent, title (string|null), kind ('FLIGHT'|'HOTEL'|'ATTRACTION'|'TRANSFER'|'ACTIVITY'|null), "
        "poi_id (int|null), slot_id (int|null), leg_id (int|null), seats (int|null), hold_tickets (bool), "
        "choice ('APPROVE'|'REJECT'|'ABSTAIN'|null), span_start_iso (string|null), span_end_iso (string|null), est_cost_inr (number|null).\n"
        "Use 'NONE' for normal chat or human task assignments."
    )
    user_prompt = (
        f"Legs: {json.dumps(legs_brief)}\n"
        f"POIs/Slots: {json.dumps(poi_brief)}\n"
        f"Readiness: {json.dumps(snapshot.get('readiness', {}))}\n"
        f"Message: {text}"
    )
    try:
        if settings.openai_api_key:
            with httpx.Client(timeout=7.0) as client:
                res = client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                    json={
                        "model": settings.openai_model or "gpt-4o-mini",
                        "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.1,
                    },
                )
                if res.status_code == 200:
                    data = json.loads(res.json()["choices"][0]["message"]["content"])
                    if data.get("intent") and data["intent"] != "NONE":
                        return data
        if settings.gemini_api_key:
            model_name = settings.gemini_model or "gemini-2.5-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={settings.gemini_api_key}"
            with httpx.Client(timeout=6.0) as client:
                res = client.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": f"{sys_prompt}\n\n{user_prompt}"}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                    },
                )
                if res.status_code == 200:
                    data = json.loads(res.json()["candidates"][0]["content"]["parts"][0]["text"])
                    if data.get("intent") and data["intent"] != "NONE":
                        return data
    except Exception as exc:
        logger.warning("LLM plan router fallback: %s", exc)
    return None


def _build_compact_plan_status_reply(snapshot: dict[str, Any]) -> str:
    r = snapshot.get("readiness") or {}
    itin = snapshot.get("active_itinerary")
    budget_ceil = snapshot.get("group_budget_ceiling")
    budget_note = f" | Budget: INR {float(budget_ceil):,.0f}" if budget_ceil else ""
    if not itin:
        return (
            "**Plan Status · Not Started**\n"
            f"- Legs: 0 scheduled{budget_note}\n"
            "- Next: Ask `@copilot make a plan to <city>` (train, car, bus, or flight)"
        )
    legs = itin.get("legs") or []
    spots_line = ", ".join(f"{l['kind']}: {l['title'][:28]}" for l in legs[:3])
    if len(legs) > 3:
        spots_line += f" +{len(legs) - 3} more"
    total_cost = float(r.get("total_cost_inr") or 0)
    within = ""
    if budget_ceil:
        within = " (Within Budget)" if total_cost <= float(budget_ceil) else " (Over Budget)"
    return (
        f"**Plan v{itin.get('version', 1)} · {itin.get('status', 'DRAFT')}**\n"
        f"- Spots ({len(legs)}): {spots_line or 'None'}\n"
        f"- Tickets Held: {r.get('active_holds_count', 0)} | Est. Total: INR {total_cost:,.0f}{budget_note}{within}\n"
        f"- Acceptance: {r.get('approve_count', 0)}/{r.get('member_count', 0)} members | Next: {r.get('next_step')}"
    )


def _post_agent_message(
    *,
    conversation_id: int,
    body: str,
    message_type: str = "TEXT",
    reply_to_message_id: Optional[int] = None,
    agent_metadata: dict[str, Any] | None = None,
    viewer_user_id: Optional[int] = None,
) -> dict[str, Any]:
    return chat_repo.create_message(
        conversation_id=conversation_id,
        sender_id=None,
        sender_name="Yatra Copilot",
        sender_type="AGENT",
        message_type=message_type,
        body=_strip_emojis(body),
        reply_to_message_id=reply_to_message_id,
        agent_metadata=agent_metadata or {},
        viewer_user_id=viewer_user_id,
    )


def _is_plan_followup(conversation_id: int, message: dict[str, Any], viewer_user_id: int) -> bool:
    """True when the user replied to a Copilot plan message or sent an immediate transport/plan follow-up."""
    body = message.get("body") or ""
    lower = body.lower().strip()
    if len(lower.split()) > 14:
        return False
    is_followup_phrase = any(
        k in lower
        for k in (
            "by plane", "via plane", "by flight", "via flight",
            "by car", "via car", "by cab", "via cab",
            "by train", "via train", "by bus", "via bus",
            "switch to ", "make it ", "change to ",
        )
    ) or ai_planner.parse_prompt_date(body) is not None
    if not is_followup_phrase:
        return False
    recent = chat_repo.list_messages(conversation_id, viewer_user_id, limit=6)
    recent = chat_repo.get_recent_messages(conversation_id, limit=8)
    prev_msgs = [m for m in recent if int(m["message_id"]) < int(message["message_id"])]
    if not prev_msgs:
        return False
    last_msg = prev_msgs[-1]
    if last_msg.get("sender_type") == "AGENT":
        return True
    if message.get("reply_to_message_id"):
        replied = next((m for m in prev_msgs if int(m["message_id"]) == int(message["reply_to_message_id"])), None)
        if replied and replied.get("sender_type") == "AGENT":
            return True
    return False


def _merge_recent_plan_prompt(conv_id: int, text: str) -> str:
    """Combines recent user context (destination/transport) when a follow-up gives only budget/date."""
    if ai_planner.extract_destination(text, fallback="") != "":
        return text
    recent = chat_repo.get_recent_messages(conv_id, limit=8)
    user_bits = [
        m.get("body") or ""
        for m in recent
        if m.get("sender_type") == "USER"
    ]
    return " | ".join([*user_bits[-3:], text])


def handle_plan_message(
    *,
    conversation: dict[str, Any],
    message: dict[str, Any],
    sender_user_id: int,
    sender_name: str,
    explicit_invoke: bool,
) -> Optional[dict[str, Any]]:
    """
    Intercepts trip-plan-oriented messages (spots, tickets, acceptance, full plans).
    Automatically links +New GROUP chats to a Trip when a planning intent is detected.
    Returns None if the message is general chat or a standard human task assignment.
    """
    if conversation.get("kind") == "DIRECT":
        return None
    conv_id = int(conversation["conversation_id"])
    if not explicit_invoke and not _is_plan_followup(conv_id, message, sender_user_id):
        return None

    text = message.get("body") or ""
    # Let normal human task assignments ("Assign X to Arya tomorrow") stay on chat_task flow
    if re.search(r"\b(?:assign(?:ed)?\s+to|responsible\s+for|owner\s+for)\b", text.lower()):
        return None

    trip_id = conversation.get("trip_id")
    events: list[tuple[str, dict[str, Any]]] = []
    if not trip_id:
        probe = _detect_plan_intent_local(
            text=text,
            snapshot={"active_itinerary": None, "member_count": 1},
            explicit_invoke=explicit_invoke,
        )
        if not probe:
            return None
        trip_id = trip_repo.ensure_trip_for_conversation(conversation, sender_user_id)
        conversation["trip_id"] = trip_id
        events.append(("conversation_updated", {"conversation_id": conv_id, "trip_id": trip_id}))

    trip_id = int(trip_id)
    mode = conversation.get("agent_mode", "ACTIVE")

    snapshot = itinerary_repo.get_trip_plan_snapshot(trip_id)
    # Treat direct follow-up ("by plane") as explicit plan context for local detector
    local_intent = _detect_plan_intent_local(text=text, snapshot=snapshot, explicit_invoke=True)
    llm_intent = _detect_plan_intent_llm(text=text, snapshot=snapshot) if explicit_invoke or local_intent else None

    intent_data = local_intent or llm_intent
    if not intent_data:
        return None
    if llm_intent and local_intent and llm_intent.get("intent") == local_intent.get("intent"):
        # Merge LLM structured fields with local matched entities
        intent_data = {**llm_intent, **local_intent}

    intent_name = intent_data["intent"]
    active_itin = snapshot.get("active_itinerary")
    member_count = max(1, int(snapshot.get("member_count") or 1))

    # 1) Non-destructive: Draft Full Plan
    if intent_name == "DRAFT_FULL_PLAN":
        combined_prompt = _merge_recent_plan_prompt(conv_id, intent_data.get("prompt") or text)
        draft_res = ai_planner.draft_itinerary_with_self_correction(
            trip_id=trip_id,
            user_id=sender_user_id,
            prompt=combined_prompt,
        )
        itin = draft_res["itinerary"]
        legs = draft_res.get("legs") or itin.get("legs") or []
        refreshed = itinerary_repo.get_trip_plan_snapshot(trip_id)
        budget_ceil = refreshed.get("group_budget_ceiling")
        total_cost = sum(float(l.get("est_cost_inr") or 0) for l in legs)
        leg_lines = "\n".join(f"- {l['kind']}: {l['title']} (INR {float(l.get('est_cost_inr') or 0):,.0f})" for l in legs[:4])
        budget_part = f" | Budget: INR {float(budget_ceil):,.0f}" if budget_ceil else ""
        reply = (
            f"**Plan v{itin['version']} Drafted · {itin.get('summary') or 'Trip Plan'}**\n"
            f"{leg_lines}\n"
            f"- Total Est: INR {total_cost:,.0f} ({member_count} members{budget_part}) | Next: Send for approval"
        )
        audit = chat_task_repo.create_agent_audit(
            conversation_id=conv_id,
            trigger_message_id=int(message["message_id"]),
            agent_mode=mode,
            classification="PLAN_DRAFT",
            summary=f"Drafted Plan v{itin['version']} with {len(legs)} legs.",
            action_taken="PLAN_DRAFTED",
            authorized_by_user_id=sender_user_id,
        )
        agent_msg = _post_agent_message(
            conversation_id=conv_id,
            body=reply,
            message_type="PLAN_SUMMARY",
            reply_to_message_id=int(message["message_id"]),
            agent_metadata={
                "classification": "PLAN_DRAFT",
                "itinerary_id": int(itin["itinerary_id"]),
                "trip_id": trip_id,
                "audit_id": audit["audit_id"],
            },
            viewer_user_id=sender_user_id,
        )
        events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "itinerary_id": itin["itinerary_id"]}))
        return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": audit, "events": events}

    # 1b) Update Dates / Budget on active trip & plan
    if intent_name == "UPDATE_PLAN_DETAILS":
        p_date = intent_data.get("parsed_date")
        p_budget = intent_data.get("parsed_budget")
        trip_repo.update_trip_preferences(
            trip_id,
            start_date=p_date.date() if p_date else None,
            budget_ceiling=(round(float(p_budget) / max(1, member_count), 2) if p_budget else None),
        )
        refreshed = itinerary_repo.get_trip_plan_snapshot(trip_id)
        ref_itin = refreshed.get("active_itinerary") or active_itin
        total_cost = float((refreshed.get("readiness") or {}).get("total_cost_inr") or 0)
        budget_ceil = refreshed.get("group_budget_ceiling")
        lines = []
        if p_date:
            lines.append(f"- Travel Window: {p_date.strftime('%d %b %Y')} (4-day window updated)")
        if budget_ceil:
            status_lbl = "Within Budget" if total_cost <= float(budget_ceil) else "Over Budget"
            lines.append(f"- Plan Cost: INR {total_cost:,.0f} vs Budget INR {float(budget_ceil):,.0f} ({status_lbl})")
        else:
            lines.append(f"- Plan Cost: INR {total_cost:,.0f} ({member_count} members)")
        lines.append(f"- Next: {(refreshed.get('readiness') or {}).get('next_step', 'Send for approval')}")
        reply = f"**Plan v{ref_itin['version']} Preferences Updated**\n" + "\n".join(lines)
        audit = chat_task_repo.create_agent_audit(
            conversation_id=conv_id,
            trigger_message_id=int(message["message_id"]),
            agent_mode=mode,
            classification="PLAN_DRAFT",
            summary="Updated trip dates and/or budget ceiling.",
            action_taken="PLAN_PREFERENCES_UPDATED",
            authorized_by_user_id=sender_user_id,
        )
        agent_msg = _post_agent_message(
            conversation_id=conv_id,
            body=reply,
            message_type="PLAN_SUMMARY",
            reply_to_message_id=int(message["message_id"]),
            agent_metadata={"classification": "PLAN_STATUS", "trip_id": trip_id, "itinerary_id": int(ref_itin["itinerary_id"]) if ref_itin else None},
            viewer_user_id=sender_user_id,
        )
        events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "itinerary_id": int(ref_itin["itinerary_id"]) if ref_itin else None}))
        return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": audit, "events": events}

    # 2) Change transport mode (updates DRAFT immediately, or proposes confirmation if PROPOSED/APPROVED)
    if intent_name == "CHANGE_TRANSPORT":
        t_mode = intent_data.get("transport_mode") or ai_planner._infer_transport_mode(text)
        dest = (snapshot.get("trip") or {}).get("title") or "Destination"
        if active_itin:
            for l in active_itin.get("legs") or []:
                meta_dest = (l.get("supplier_meta") or {}).get("destination")
                if meta_dest:
                    dest = meta_dest
                    break
        base_dt = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
        if active_itin and active_itin.get("legs"):
            first_leg = active_itin["legs"][0]
            base_dt = _parse_iso_dt(str(first_leg.get("span_start"))) or base_dt
        spec = ai_planner._build_transport_leg_spec(dest, t_mode, member_count, base_dt)
        if not spec:
            return None
        transport_leg = next((l for l in (active_itin or {}).get("legs", []) if l.get("kind") in ("FLIGHT", "TRANSFER")), None)

        if active_itin and active_itin.get("status") == "DRAFT":
            if transport_leg:
                itinerary_repo.update_leg(
                    int(transport_leg["leg_id"]),
                    {
                        "kind": spec["kind"],
                        "title": spec["title"],
                        "est_cost_inr": spec["est_cost_inr"],
                        "supplier_meta": spec["supplier_meta"],
                    },
                )
            else:
                p_ids = [int(m["user_id"]) for m in chat_repo.list_members(conv_id)]
                itinerary_repo.add_leg_with_participants(
                    itinerary_id=int(active_itin["itinerary_id"]),
                    poi_id=None,
                    slot_id=None,
                    kind=spec["kind"],
                    title=spec["title"],
                    span_start=spec["start"],
                    span_end=spec["end"],
                    est_cost_inr=spec["est_cost_inr"],
                    supplier_meta=spec["supplier_meta"],
                    participant_ids=p_ids,
                )
            refreshed = itinerary_repo.get_trip_plan_snapshot(trip_id)
            ref_itin = refreshed.get("active_itinerary") or active_itin
            legs = ref_itin.get("legs") or []
            total_cost = sum(float(l.get("est_cost_inr") or 0) for l in legs)
            leg_lines = "\n".join(f"- {l['kind']}: {l['title']} (INR {float(l.get('est_cost_inr') or 0):,.0f})" for l in legs[:4])
            reply = (
                f"**Plan v{ref_itin['version']} Updated ({t_mode.title()})**\n"
                f"{leg_lines}\n"
                f"- Total Est: INR {total_cost:,.0f} ({member_count} members)"
            )
            audit = chat_task_repo.create_agent_audit(
                conversation_id=conv_id,
                trigger_message_id=int(message["message_id"]),
                agent_mode=mode,
                classification="PLAN_DRAFT",
                summary=f"Updated transport to {t_mode} on DRAFT Plan v{ref_itin['version']}.",
                action_taken="TRANSPORT_UPDATED",
                authorized_by_user_id=sender_user_id,
            )
            agent_msg = _post_agent_message(
                conversation_id=conv_id,
                body=reply,
                message_type="PLAN_SUMMARY",
                reply_to_message_id=int(message["message_id"]),
                agent_metadata={"classification": "PLAN_DRAFT", "itinerary_id": int(ref_itin["itinerary_id"]), "trip_id": trip_id, "audit_id": audit["audit_id"]},
                viewer_user_id=sender_user_id,
            )
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "itinerary_id": int(ref_itin["itinerary_id"])}))
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": audit, "events": events}

        if active_itin and active_itin.get("status") != "CONFIRMED":
            plan_action = chat_plan_repo.create_plan_action(
                conversation_id=conv_id,
                source_message_id=int(message["message_id"]),
                trip_id=trip_id,
                itinerary_id=int(active_itin["itinerary_id"]),
                target_leg_id=int(transport_leg["leg_id"]) if transport_leg else None,
                action_type="CHANGE_TRANSPORT",
                title=f"Switch transport to {spec['title'][:65]}",
                summary=f"{spec['kind']} · INR {spec['est_cost_inr']:,.0f}",
                payload={"kind": spec["kind"], "title": spec["title"], "est_cost_inr": spec["est_cost_inr"], "supplier_meta": spec["supplier_meta"], "span_start": spec["start"].isoformat(), "span_end": spec["end"].isoformat()},
                requested_by_user_id=sender_user_id,
            )
            reply = (
                f"**Transport Update Proposal**\n"
                f"- New: {spec['title']} ({spec['kind']})\n"
                f"- Est Cost: INR {spec['est_cost_inr']:,.0f} ({member_count} members)"
            )
            audit = chat_task_repo.create_agent_audit(
                conversation_id=conv_id,
                trigger_message_id=int(message["message_id"]),
                agent_mode=mode,
                classification="PLAN_ACTION",
                summary=plan_action["title"],
                action_taken="PLAN_ACTION_PROPOSED",
            )
            agent_msg = _post_agent_message(
                conversation_id=conv_id,
                body=reply,
                message_type="AGENT_PROPOSAL",
                reply_to_message_id=int(message["message_id"]),
                agent_metadata={"classification": "PLAN_ACTION", "plan_action_id": plan_action["action_id"], "trip_id": trip_id, "audit_id": audit["audit_id"]},
                viewer_user_id=sender_user_id,
            )
            chat_plan_repo.update_plan_action(plan_action["action_id"], {"source_message_id": int(agent_msg["message_id"])})
            plan_action = chat_plan_repo.get_plan_action(plan_action["action_id"])
            events.append(("plan_action_new", {"conversation_id": conv_id, "plan_action": plan_action}))
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": plan_action, "audit": audit, "events": events}

    # 3) Non-destructive: Plan Status Check
    if intent_name == "PLAN_STATUS":
        reply = _build_compact_plan_status_reply(snapshot)
        audit = chat_task_repo.create_agent_audit(
            conversation_id=conv_id,
            trigger_message_id=int(message["message_id"]),
            agent_mode=mode,
            classification="PLAN_STATUS",
            summary="Reported live plan readiness.",
            action_taken="PLAN_STATUS_REPORTED",
        )
        agent_msg = _post_agent_message(
            conversation_id=conv_id,
            body=reply,
            message_type="PLAN_SUMMARY",
            reply_to_message_id=int(message["message_id"]),
            agent_metadata={"classification": "PLAN_STATUS", "trip_id": trip_id, "itinerary_id": active_itin["itinerary_id"] if active_itin else None},
            viewer_user_id=sender_user_id,
        )
        return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": audit, "events": events}

    # 3) Start Group Acceptance Vote
    if intent_name == "START_APPROVAL":
        res = propose_plan_in_chat(conv_id, sender_user_id, reply_to_message_id=int(message["message_id"]))
        return {
            "agent_message": res["agent_message"],
            "proposed_task": None,
            "plan_action": None,
            "audit": res["audit"],
            "events": res["events"],
        }

    # 4) Cast Member Vote in Chat
    if intent_name == "CAST_VOTE":
        active_prop = snapshot.get("active_proposal")
        if not active_prop:
            # Start proposal first, then cast sender's vote
            prop_res = propose_plan_in_chat(conv_id, sender_user_id, post_message=False)
            active_prop = prop_res["proposal"]
        choice = intent_data.get("choice") or "APPROVE"
        res = vote_plan_in_chat(
            conv_id,
            int(active_prop["proposal_id"]),
            sender_user_id,
            choice,
            reply_to_message_id=int(message["message_id"]),
        )
        return {
            "agent_message": res["agent_message"],
            "proposed_task": None,
            "plan_action": None,
            "audit": res["audit"],
            "events": res["events"],
        }

    # 5) Finalize Group Approval (requires ALL group members accepted)
    if intent_name == "FINALIZE_APPROVAL":
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(active_itin["itinerary_id"]) if active_itin else None,
            proposal_id=int(snapshot["active_proposal"]["proposal_id"]) if snapshot.get("active_proposal") else None,
            action_type="FINALIZE_APPROVAL",
            title="Finalize Group Plan Approval",
            summary=f"Requires all {member_count}/{member_count} members to accept.",
            payload={"itinerary_id": int(active_itin["itinerary_id"]) if active_itin else None},
            requested_by_user_id=sender_user_id,
        )
        r = snapshot.get("readiness") or {}
        reply = (
            f"**Confirm Plan Approval**\n"
            f"- Approvals: {r.get('approve_count', 0)}/{member_count} members\n"
            f"- Action: Click **Confirm & Apply** once all members accept"
        )
        audit = chat_task_repo.create_agent_audit(
            conversation_id=conv_id,
            trigger_message_id=int(message["message_id"]),
            agent_mode=mode,
            classification="PLAN_ACTION",
            summary="Proposed plan approval finalization.",
            action_taken="PLAN_ACTION_PROPOSED",
        )
        agent_msg = _post_agent_message(
            conversation_id=conv_id,
            body=reply,
            message_type="AGENT_PROPOSAL",
            reply_to_message_id=int(message["message_id"]),
            agent_metadata={"classification": "PLAN_ACTION", "plan_action_id": plan_action["action_id"], "trip_id": trip_id},
            viewer_user_id=sender_user_id,
        )
        chat_plan_repo.update_plan_action(plan_action["action_id"], {"source_message_id": int(agent_msg["message_id"])})
        plan_action = chat_plan_repo.get_plan_action(plan_action["action_id"])
        events.append(("plan_action_new", {"conversation_id": conv_id, "plan_action": plan_action}))
        return {"agent_message": agent_msg, "proposed_task": None, "plan_action": plan_action, "audit": audit, "events": events}

    # 6) Mutating Plan Actions -> Create PENDING_CONFIRMATION card
    if intent_name == "ADD_SPOT":
        poi = intent_data.get("poi_match")
        if not poi and intent_data.get("poi_id"):
            poi = next((p for p in inventory_repo.search_pois_and_slots("", min_seats=1) if int(p["poi_id"]) == int(intent_data["poi_id"])), None)
        slots = poi.get("available_slots", []) if poi else []
        chosen_slot = None
        if slots:
            if intent_data.get("slot_id"):
                chosen_slot = next((s for s in slots if int(s["slot_id"]) == int(intent_data["slot_id"])), slots[0])
            elif "sunset" in text.lower() or "evening" in text.lower():
                chosen_slot = next((s for s in slots if "sunset" in s["circuit"].lower() or "16:00" in str(s["window_start"])), slots[0])
            else:
                chosen_slot = slots[0]

        if chosen_slot:
            span_start = _parse_iso_dt(str(chosen_slot["window_start"]))
            span_end = _parse_iso_dt(str(chosen_slot["window_end"]))
            title = f"{poi['name']} — {chosen_slot['circuit']}"[:170]
            kind = "ATTRACTION"
            est_cost = float(chosen_slot["price_inr"]) * member_count
        else:
            t_start, t_end = _parse_time_hint(text)
            span_start = _parse_iso_dt(intent_data.get("span_start_iso")) or t_start or (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
            span_end = _parse_iso_dt(intent_data.get("span_end_iso")) or t_end or (span_start + timedelta(hours=2))
            cleaned = re.sub(r"@copilot|@agent|\b(add|to|the|plan|please|visit|spot|include)\b", " ", text, flags=re.IGNORECASE)
            cleaned = " ".join(cleaned.split()).strip(" .,-")
            title = (intent_data.get("title") or (poi["name"] if poi else cleaned) or "Custom Spot")[:170]
            kind = intent_data.get("kind") or ("TRANSFER" if any(k in text.lower() for k in ("train", "car", "cab", "bus", "transfer")) else "HOTEL" if any(k in text.lower() for k in ("hotel", "stay", "resort")) else "ATTRACTION")
            est_cost = float(intent_data.get("est_cost_inr") or 0.0)

        hold_tickets = bool(intent_data.get("hold_tickets") and chosen_slot)
        payload = {
            "kind": kind,
            "title": title,
            "span_start": span_start.isoformat() if span_start else None,
            "span_end": span_end.isoformat() if span_end else None,
            "est_cost_inr": est_cost,
            "seats": member_count,
            "hold_tickets": hold_tickets,
        }
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(active_itin["itinerary_id"]) if active_itin else None,
            poi_id=int(poi["poi_id"]) if poi else None,
            slot_id=int(chosen_slot["slot_id"]) if chosen_slot else None,
            action_type="ADD_SPOT",
            title=f"Add {title[:80]}",
            summary=f"{kind} · {_fmt_dt(span_start)} -> {_fmt_dt(span_end)}",
            payload=payload,
            requested_by_user_id=sender_user_id,
        )
        slot_line = (
            f"\n- Tickets: Hold {member_count} seats ({chosen_slot['seats_remaining']} left)"
            if chosen_slot
            else ""
        )
        reply = (
            f"**Add Spot Proposal**\n"
            f"- Place: {title}\n"
            f"- Time: {_fmt_dt(span_start)} | Est: INR {est_cost:,.0f}{slot_line}"
        )

    elif intent_name == "HOLD_TICKETS":
        poi = intent_data.get("poi_match")
        slots = poi.get("available_slots", []) if poi else inventory_repo.list_slots()
        chosen_slot = slots[0] if slots else None
        if not chosen_slot:
            reply = "**No Ticket Slots Found**\n- Ask `@copilot plan status` or specify a monument/city."
            agent_msg = _post_agent_message(conversation_id=conv_id, body=reply, reply_to_message_id=int(message["message_id"]), viewer_user_id=sender_user_id)
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": None, "events": events}
        seats = int(intent_data.get("seats") or member_count)
        est_cost = float(chosen_slot["price_inr"]) * seats
        matched_leg = next((l for l in (active_itin or {}).get("legs", []) if int(l.get("slot_id") or 0) == int(chosen_slot["slot_id"])), None)
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(active_itin["itinerary_id"]) if active_itin else None,
            target_leg_id=int(matched_leg["leg_id"]) if matched_leg else None,
            poi_id=int(chosen_slot["poi_id"]),
            slot_id=int(chosen_slot["slot_id"]),
            action_type="HOLD_TICKETS",
            title=f"Hold {seats} tickets · {chosen_slot['poi_name'][:60]}",
            summary=f"{chosen_slot['circuit']} · INR {est_cost:,.0f}",
            payload={"seats": seats, "est_cost_inr": est_cost},
            requested_by_user_id=sender_user_id,
        )
        reply = (
            f"**Ticket Hold Proposal**\n"
            f"- Spot: {chosen_slot['poi_name']} ({chosen_slot['circuit']})\n"
            f"- Seats: {seats} ({chosen_slot.get('seats_remaining', '?')} left) | Cost: INR {est_cost:,.0f}"
        )

    elif intent_name == "RELEASE_TICKETS":
        hold = intent_data.get("hold")
        if not hold:
            reply = "**No Active Ticket Holds**\n- There are no held tickets to release."
            agent_msg = _post_agent_message(conversation_id=conv_id, body=reply, reply_to_message_id=int(message["message_id"]), viewer_user_id=sender_user_id)
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": None, "events": events}
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(active_itin["itinerary_id"]) if active_itin else None,
            hold_id=int(hold["hold_id"]),
            slot_id=int(hold["slot_id"]),
            action_type="RELEASE_TICKETS",
            title=f"Release {hold['seats']} tickets · {hold.get('poi_name', 'Slot')}",
            summary=f"Hold #{hold['hold_id']}",
            payload={"hold_id": int(hold["hold_id"]), "seats": int(hold["seats"])},
            requested_by_user_id=sender_user_id,
        )
        reply = (
            f"**Release Ticket Hold**\n"
            f"- Hold #{hold['hold_id']}: {hold.get('poi_name', 'Ticket')} ({hold['seats']} seats)"
        )

    elif intent_name == "REMOVE_SPOT":
        leg = intent_data.get("leg")
        if not leg and intent_data.get("leg_id"):
            leg = next((l for l in (active_itin or {}).get("legs", []) if int(l["leg_id"]) == int(intent_data["leg_id"])), None)
        if not leg:
            reply = "**Spot Not Found**\n- Specify which leg/spot in the active plan to remove."
            agent_msg = _post_agent_message(conversation_id=conv_id, body=reply, reply_to_message_id=int(message["message_id"]), viewer_user_id=sender_user_id)
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": None, "events": events}
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(leg["itinerary_id"]),
            target_leg_id=int(leg["leg_id"]),
            action_type="REMOVE_SPOT",
            title=f"Remove {leg['title'][:75]}",
            summary=f"{leg['kind']} · INR {float(leg.get('est_cost_inr') or 0):,.0f}",
            payload={"leg_id": int(leg["leg_id"]), "title": leg["title"]},
            requested_by_user_id=sender_user_id,
        )
        reply = (
            f"**Remove Spot Proposal**\n"
            f"- Spot: {leg['title']} ({leg['kind']})\n"
            f"- Impact: Frees schedule slot & any linked ticket hold"
        )

    elif intent_name == "RESCHEDULE_SPOT":
        leg = intent_data.get("leg")
        if not leg and intent_data.get("leg_id"):
            leg = next((l for l in (active_itin or {}).get("legs", []) if int(l["leg_id"]) == int(intent_data["leg_id"])), None)
        if not leg:
            reply = "**Spot Not Found**\n- Specify which leg/spot in the active plan to reschedule."
            agent_msg = _post_agent_message(conversation_id=conv_id, body=reply, reply_to_message_id=int(message["message_id"]), viewer_user_id=sender_user_id)
            return {"agent_message": agent_msg, "proposed_task": None, "plan_action": None, "audit": None, "events": events}
        cur_start = _parse_iso_dt(str(leg.get("span_start"))) or datetime.now(timezone.utc)
        cur_end = _parse_iso_dt(str(leg.get("span_end"))) or (cur_start + timedelta(hours=2))
        duration = max(timedelta(hours=1), cur_end - cur_start)
        new_start, _ = _parse_time_hint(text, base_dt=cur_start)
        if intent_data.get("span_start_iso"):
            new_start = _parse_iso_dt(intent_data["span_start_iso"]) or new_start
        if not new_start:
            shift_m = re.search(r"(\d+)\s*(?:hour|hr|hrs)", text.lower())
            shift_h = int(shift_m.group(1)) if shift_m else 2
            new_start = cur_start + timedelta(hours=shift_h)
        new_end = _parse_iso_dt(intent_data.get("span_end_iso")) or (new_start + duration)
        plan_action = chat_plan_repo.create_plan_action(
            conversation_id=conv_id,
            source_message_id=int(message["message_id"]),
            trip_id=trip_id,
            itinerary_id=int(leg["itinerary_id"]),
            target_leg_id=int(leg["leg_id"]),
            action_type="RESCHEDULE_SPOT",
            title=f"Reschedule {leg['title'][:70]}",
            summary=f"{_fmt_dt(new_start)} -> {_fmt_dt(new_end)}",
            payload={"leg_id": int(leg["leg_id"]), "span_start": new_start.isoformat(), "span_end": new_end.isoformat()},
            requested_by_user_id=sender_user_id,
        )
        reply = (
            f"**Reschedule Proposal**\n"
            f"- Spot: {leg['title']}\n"
            f"- New Time: {_fmt_dt(new_start)} -> {_fmt_dt(new_end)}"
        )
    else:
        return None

    audit = chat_task_repo.create_agent_audit(
        conversation_id=conv_id,
        trigger_message_id=int(message["message_id"]),
        agent_mode=mode,
        classification="PLAN_ACTION",
        summary=plan_action["title"],
        action_taken="PLAN_ACTION_PROPOSED",
    )
    agent_msg = _post_agent_message(
        conversation_id=conv_id,
        body=reply,
        message_type="AGENT_PROPOSAL",
        reply_to_message_id=int(message["message_id"]),
        agent_metadata={"classification": "PLAN_ACTION", "plan_action_id": plan_action["action_id"], "trip_id": trip_id, "audit_id": audit["audit_id"]},
        viewer_user_id=sender_user_id,
    )
    chat_plan_repo.update_plan_action(plan_action["action_id"], {"source_message_id": int(agent_msg["message_id"])})
    plan_action = chat_plan_repo.get_plan_action(plan_action["action_id"])
    events.append(("plan_action_new", {"conversation_id": conv_id, "plan_action": plan_action}))
    return {"agent_message": agent_msg, "proposed_task": None, "plan_action": plan_action, "audit": audit, "events": events}


def respond_to_plan_action(
    *,
    action_id: int,
    actor_user_id: int,
    decision: str,
    span_start: Optional[datetime] = None,
    span_end: Optional[datetime] = None,
    seats: Optional[int] = None,
    hold_tickets: Optional[bool] = None,
    auto_resolve_conflict: bool = True,
) -> dict[str, Any]:
    action = chat_plan_repo.get_plan_action(action_id)
    if not action:
        raise NotFoundError(f"Plan action {action_id} not found")

    conv_id = int(action["conversation_id"])
    conv = chat_repo.get_conversation(conv_id)
    if not conv:
        raise NotFoundError("Conversation not found")

    member = chat_repo.get_member(conv_id, actor_user_id)
    chat_permission_service.require_membership(member)

    is_privileged = chat_permission_service.get_role_rank(member.get("role")) >= chat_permission_service.ROLE_RANK["MODERATOR"]
    is_requester = action.get("requested_by_user_id") and int(action["requested_by_user_id"]) == int(actor_user_id)
    if not (is_privileged or is_requester):
        raise DomainError("Only group Owners/Admins/Moderators or the requester can confirm this plan action.")

    if action["status"] != "PENDING_CONFIRMATION":
        raise ConflictError(f"Plan action was already {action['status'].lower()}.")

    if decision == "REJECT":
        claimed = chat_plan_repo.claim_plan_action_decision(action_id, actor_user_id, "REJECTED")
        if not claimed:
            raise ConflictError("Plan action was already decided.")
        chat_task_repo.create_agent_audit(
            conversation_id=conv_id,
            trigger_message_id=action.get("source_message_id"),
            agent_mode=conv.get("agent_mode", "ACTIVE"),
            classification="PLAN_ACTION",
            summary=f"Rejected: {action['title']}",
            action_taken="PLAN_ACTION_REJECTED",
            authorized_by_user_id=actor_user_id,
        )
        return {"plan_action": claimed, "created_leg": None, "hold": None, "events": [("plan_action_updated", {"conversation_id": conv_id, "plan_action": claimed})]}

    claimed = chat_plan_repo.claim_plan_action_decision(action_id, actor_user_id, "APPLIED")
    if not claimed:
        raise ConflictError("Plan action was already decided.")

    trip_id = int(action["trip_id"])
    payload = action.get("payload_json") or {}
    atype = action["action_type"]
    created_leg = None
    created_hold = None
    events: list[tuple[str, dict[str, Any]]] = []

    try:
        if atype == "ADD_SPOT":
            itin_id = action.get("itinerary_id")
            if not itin_id:
                itins = itinerary_repo.list_trip_itineraries(trip_id)
                itin_id = int(itins[0]["itinerary_id"]) if itins else int(itinerary_repo.create_itinerary(trip_id, f"Plan for {conv['title']}")["itinerary_id"])
            itin = itinerary_repo.get_itinerary(int(itin_id))
            if itin and itin.get("status") == "CONFIRMED":
                raise ConflictError("Cannot add spots to an already CONFIRMED itinerary.")

            s_start = span_start or _parse_iso_dt(payload.get("span_start")) or (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
            s_end = span_end or _parse_iso_dt(payload.get("span_end")) or (s_start + timedelta(hours=2))
            if s_end <= s_start:
                s_end = s_start + timedelta(hours=2)
            dur = s_end - s_start

            p_ids = [int(m["user_id"]) for m in chat_repo.list_members(conv_id)]
            attempts = 0
            while True:
                attempts += 1
                try:
                    created_leg = itinerary_repo.add_leg_with_participants(
                        itinerary_id=int(itin_id),
                        poi_id=action.get("poi_id"),
                        slot_id=action.get("slot_id"),
                        kind=payload.get("kind") or "ATTRACTION",
                        title=payload.get("title") or action["title"],
                        span_start=s_start,
                        span_end=s_end,
                        est_cost_inr=float(payload.get("est_cost_inr") or 0.0),
                        supplier_meta={"source_plan_action_id": action_id},
                        participant_ids=p_ids,
                    )
                    break
                except psycopg.Error as exc:
                    if getattr(exc, "sqlstate", None) == "23P01" and auto_resolve_conflict and attempts < 4:
                        s_start = s_start + timedelta(hours=3)
                        s_end = s_start + dur
                        continue
                    raise

            want_hold = hold_tickets if hold_tickets is not None else bool(payload.get("hold_tickets"))
            if want_hold and action.get("slot_id"):
                seat_cnt = int(seats or payload.get("seats") or max(1, len(p_ids)))
                try:
                    created_hold = inventory_repo.create_hold(int(action["slot_id"]), seat_cnt, int(created_leg["leg_id"]))
                except Exception:
                    try:
                        itinerary_repo.delete_leg(int(created_leg["leg_id"]))
                    except Exception:
                        pass
                    raise
                events.append(("hold_updated", {"conversation_id": conv_id, "trip_id": trip_id, "hold": created_hold}))

            updated_action = chat_plan_repo.update_plan_action(
                action_id,
                {"itinerary_id": int(itin_id), "target_leg_id": int(created_leg["leg_id"]), "hold_id": int(created_hold["hold_id"]) if created_hold else None},
            )
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "leg": created_leg}))

        elif atype == "REMOVE_SPOT":
            leg_id = int(action.get("target_leg_id") or payload.get("leg_id"))
            existing = itinerary_repo.get_leg(leg_id)
            if not existing:
                raise NotFoundError("Target leg no longer exists.")
            itin = itinerary_repo.get_itinerary(int(existing["itinerary_id"]))
            if itin and itin.get("status") == "CONFIRMED":
                raise ConflictError("Confirmed itinerary legs cannot be removed.")
            itinerary_repo.delete_leg(leg_id)
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "removed_leg_id": leg_id}))
            events.append(("hold_updated", {"conversation_id": conv_id, "trip_id": trip_id}))

        elif atype == "CHANGE_TRANSPORT":
            leg_id = action.get("target_leg_id")
            if leg_id:
                updated_leg = itinerary_repo.update_leg(
                    int(leg_id),
                    {
                        "kind": payload.get("kind") or "TRANSFER",
                        "title": payload.get("title") or action["title"],
                        "est_cost_inr": float(payload.get("est_cost_inr") or 0.0),
                        "supplier_meta": payload.get("supplier_meta") or {},
                    },
                )
            else:
                itin_id = int(action["itinerary_id"])
                s_start = _parse_iso_dt(payload.get("span_start")) or datetime.now(timezone.utc)
                s_end = _parse_iso_dt(payload.get("span_end")) or (s_start + timedelta(hours=3))
                p_ids = [int(m["user_id"]) for m in chat_repo.list_members(conv_id)]
                updated_leg = itinerary_repo.add_leg_with_participants(
                    itinerary_id=itin_id,
                    poi_id=None,
                    slot_id=None,
                    kind=payload.get("kind") or "TRANSFER",
                    title=payload.get("title") or action["title"],
                    span_start=s_start,
                    span_end=s_end,
                    est_cost_inr=float(payload.get("est_cost_inr") or 0.0),
                    supplier_meta=payload.get("supplier_meta") or {},
                    participant_ids=p_ids,
                )
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "leg": updated_leg}))

        elif atype == "RESCHEDULE_SPOT":
            leg_id = int(action.get("target_leg_id") or payload.get("leg_id"))
            existing = itinerary_repo.get_leg(leg_id)
            if not existing:
                raise NotFoundError("Target leg no longer exists.")
            itin = itinerary_repo.get_itinerary(int(existing["itinerary_id"]))
            if itin and itin.get("status") == "CONFIRMED":
                raise ConflictError("Confirmed itinerary legs cannot be rescheduled.")
            s_start = span_start or _parse_iso_dt(payload.get("span_start"))
            s_end = span_end or _parse_iso_dt(payload.get("span_end"))
            updated_leg = itinerary_repo.update_leg(leg_id, {"span_start": s_start, "span_end": s_end})
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "leg": updated_leg}))

        elif atype == "HOLD_TICKETS":
            slot_id = int(action["slot_id"])
            seat_cnt = int(seats or payload.get("seats") or 1)
            created_hold = inventory_repo.create_hold(slot_id, seat_cnt, action.get("target_leg_id"))
            updated_action = chat_plan_repo.update_plan_action(action_id, {"hold_id": int(created_hold["hold_id"])})
            events.append(("hold_updated", {"conversation_id": conv_id, "trip_id": trip_id, "hold": created_hold}))

        elif atype == "RELEASE_TICKETS":
            hid = int(action.get("hold_id") or payload.get("hold_id"))
            created_hold = inventory_repo.release_hold(hid)
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.append(("hold_updated", {"conversation_id": conv_id, "trip_id": trip_id, "hold": created_hold}))

        elif atype == "FINALIZE_APPROVAL":
            fin_res = finalize_plan_in_chat(conv_id, actor_user_id, itinerary_id=action.get("itinerary_id"))
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.extend(fin_res["events"])
        else:
            updated_action = claimed
    except Exception as exc:
        chat_plan_repo.update_plan_action(
            action_id,
            {"status": "PENDING_CONFIRMATION", "decided_by_user_id": None, "decided_at": None, "error_message": str(exc)[:300]},
        )
        raise

    chat_task_repo.create_agent_audit(
        conversation_id=conv_id,
        trigger_message_id=action.get("source_message_id"),
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="PLAN_ACTION",
        summary=f"Applied: {action['title']}",
        action_taken=f"PLAN_ACTION_{atype}_APPLIED",
        authorized_by_user_id=actor_user_id,
    )
    events.append(("plan_action_updated", {"conversation_id": conv_id, "plan_action": updated_action}))
    return {"plan_action": updated_action, "created_leg": created_leg, "hold": created_hold, "events": events}


def propose_plan_in_chat(
    conversation_id: int,
    actor_user_id: int,
    itinerary_id: Optional[int] = None,
    *,
    reply_to_message_id: Optional[int] = None,
    post_message: bool = True,
) -> dict[str, Any]:
    conv = chat_repo.get_conversation(conversation_id)
    if not conv or not conv.get("trip_id"):
        raise DomainError("This conversation is not linked to a trip.")
    member = chat_repo.get_member(conversation_id, actor_user_id)
    chat_permission_service.require_membership(member)

    trip_id = int(conv["trip_id"])
    snapshot = itinerary_repo.get_trip_plan_snapshot(trip_id)
    target_itin_id = itinerary_id or (snapshot.get("active_itinerary") or {}).get("itinerary_id")
    if not target_itin_id:
        raise DomainError("No itinerary exists yet. Draft a plan first.")

    prop = voting_repo.create_proposal(trip_id, int(target_itin_id), actor_user_id)
    refreshed = itinerary_repo.get_trip_plan_snapshot(trip_id)
    full_prop = next((p for p in refreshed.get("proposals", []) if int(p["proposal_id"]) == int(prop["proposal_id"])), prop)
    m_cnt = refreshed.get("member_count", 1)
    approve_cnt = full_prop.get("approve_count", 0)

    audit = chat_task_repo.create_agent_audit(
        conversation_id=conversation_id,
        trigger_message_id=reply_to_message_id,
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="GROUP_VOTE",
        summary=f"Opened group acceptance vote for Plan #{target_itin_id}.",
        action_taken="PROPOSAL_OPENED",
        authorized_by_user_id=actor_user_id,
    )
    agent_msg = None
    if post_message:
        agent_msg = _post_agent_message(
            conversation_id=conversation_id,
            body=(
                f"**Group Acceptance Open · Plan #{target_itin_id}**\n"
                f"- Approvals: {approve_cnt}/{m_cnt} members (all members must accept to proceed)\n"
                f"- Click **Approve** or **Reject** below"
            ),
            message_type="PLAN_SUMMARY",
            reply_to_message_id=reply_to_message_id,
            agent_metadata={
                "classification": "GROUP_VOTE",
                "proposal_id": int(prop["proposal_id"]),
                "itinerary_id": int(target_itin_id),
                "trip_id": trip_id,
                "audit_id": audit["audit_id"],
            },
            viewer_user_id=actor_user_id,
        )
    events = [
        ("proposal_updated", {"conversation_id": conversation_id, "trip_id": trip_id, "proposal": full_prop}),
        ("itinerary_updated", {"conversation_id": conversation_id, "trip_id": trip_id, "itinerary_id": int(target_itin_id)}),
    ]
    return {"proposal": full_prop, "agent_message": agent_msg, "audit": audit, "events": events}


def vote_plan_in_chat(
    conversation_id: int,
    proposal_id: int,
    actor_user_id: int,
    choice: str,
    *,
    reply_to_message_id: Optional[int] = None,
) -> dict[str, Any]:
    conv = chat_repo.get_conversation(conversation_id)
    if not conv or not conv.get("trip_id"):
        raise DomainError("This conversation is not linked to a trip.")
    member = chat_repo.get_member(conversation_id, actor_user_id)
    chat_permission_service.require_membership(member)

    trip_id = int(conv["trip_id"])
    voting_repo.upsert_vote(proposal_id, actor_user_id, choice)
    snapshot = itinerary_repo.get_trip_plan_snapshot(trip_id)
    full_prop = next((p for p in snapshot.get("proposals", []) if int(p["proposal_id"]) == int(proposal_id)), None)
    r = snapshot.get("readiness") or {}
    m_cnt = r.get("member_count", 1)
    req_cnt = r.get("required_votes", m_cnt)
    q_pct = r.get("quorum_pct", 100)
    app_cnt = r.get("approve_count", 0)
    rej_cnt = r.get("reject_count", 0)
    q_met = bool(r.get("quorum_met"))

    voter_name = (member or {}).get("full_name") or "Member"
    status_line = (
        f"Quorum met ({q_pct}%) — ready to click **Confirm Plan**!"
        if q_met
        else (f"Blocked by {rej_cnt} rejection(s)" if rej_cnt > 0 else f"Waiting on {max(0, req_cnt - app_cnt)} more approval(s) ({app_cnt}/{req_cnt} needed)")
    )
    audit = chat_task_repo.create_agent_audit(
        conversation_id=conversation_id,
        trigger_message_id=reply_to_message_id,
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="GROUP_VOTE",
        summary=f"{voter_name} voted {choice} ({app_cnt}/{m_cnt}).",
        action_taken="VOTE_RECORDED",
        authorized_by_user_id=actor_user_id,
    )
    # Only post a chat message when quorum is met or someone rejected (avoid vote-spamming chat)
    agent_msg = None
    if q_met or choice == "REJECT":
        agent_msg = _post_agent_message(
            conversation_id=conversation_id,
            body=(
                f"**Vote Recorded · {voter_name}: {choice}**\n"
                f"- Approvals: {app_cnt}/{m_cnt} members ({req_cnt} needed, {q_pct}% quorum)\n"
                f"- Status: {status_line}"
            ),
            message_type="PLAN_SUMMARY",
            reply_to_message_id=reply_to_message_id,
            agent_metadata={
                "classification": "GROUP_VOTE",
                "proposal_id": int(proposal_id),
                "itinerary_id": int(full_prop["itinerary_id"]) if full_prop else None,
                "trip_id": trip_id,
                "audit_id": audit["audit_id"],
            },
            viewer_user_id=actor_user_id,
        )
    events = [("proposal_updated", {"conversation_id": conversation_id, "trip_id": trip_id, "proposal": full_prop})]
    return {"proposal": full_prop, "readiness": r, "agent_message": agent_msg, "audit": audit, "events": events}


def finalize_plan_in_chat(
    conversation_id: int,
    actor_user_id: int,
    itinerary_id: Optional[int] = None,
) -> dict[str, Any]:
    conv = chat_repo.get_conversation(conversation_id)
    if not conv or not conv.get("trip_id"):
        raise DomainError("This conversation is not linked to a trip.")
    member = chat_repo.get_member(conversation_id, actor_user_id)
    chat_permission_service.require_membership(member)

    trip_id = int(conv["trip_id"])
    snapshot = itinerary_repo.get_trip_plan_snapshot(trip_id)
    target_itin_id = itinerary_id or (snapshot.get("active_itinerary") or {}).get("itinerary_id")
    if not target_itin_id:
        raise NotFoundError("No itinerary found for this trip.")

    r = snapshot.get("readiness") or {}
    req_cnt = r.get("required_votes", r.get("member_count", 1))
    q_pct = r.get("quorum_pct", 100)
    if not r.get("quorum_met"):
        raise ConflictError(
            f"Approval quorum not met: {r.get('approve_count', 0)}/{req_cnt} required votes "
            f"({q_pct}% of {r.get('member_count', 1)} members), {r.get('reject_count', 0)} rejection(s)."
        )

    approved = voting_repo.approve_itinerary(int(target_itin_id))
    audit = chat_task_repo.create_agent_audit(
        conversation_id=conversation_id,
        trigger_message_id=None,
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="GROUP_VOTE",
        summary=f"Itinerary #{target_itin_id} approved ({r['approve_count']}/{r['member_count']}, {q_pct}% quorum).",
        action_taken="ITINERARY_APPROVED",
        authorized_by_user_id=actor_user_id,
    )
    agent_msg = _post_agent_message(
        conversation_id=conversation_id,
        body=(
            f"**Plan Approved · {r['approve_count']}/{r['member_count']} ({q_pct}% Quorum Met)**\n"
            f"- Itinerary #{target_itin_id} is now APPROVED\n"
            f"- Next: Proceed to booking & payment"
        ),
        message_type="PLAN_SUMMARY",
        agent_metadata={"classification": "ITINERARY_APPROVED", "itinerary_id": int(target_itin_id), "trip_id": trip_id, "audit_id": audit["audit_id"]},
        viewer_user_id=actor_user_id,
    )
    events = [
        ("itinerary_updated", {"conversation_id": conversation_id, "trip_id": trip_id, "itinerary_id": int(target_itin_id)}),
        ("proposal_updated", {"conversation_id": conversation_id, "trip_id": trip_id}),
    ]
    return {"itinerary": approved, "agent_message": agent_msg, "audit": audit, "events": events}
