"""Copilot's trip-planning side of group chat.

A message is routed to one intent (by the model, or by rules when no model is reachable). The route is only a
suggestion: dates, seat counts, places and plan items are checked against the message and the database before
anything is said or done. Changes to a plan are proposed as a card that a person has to confirm.
"""
import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Optional

import psycopg

from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.core.timeutil import IST, at_ist, fmt_day, fmt_when, ist_today, parse_clock
from app.repositories import (
    chat_plan_repo,
    chat_repo,
    chat_task_repo,
    inventory_repo,
    itinerary_repo,
    trip_repo,
    voting_repo,
)
from app.services import ai_planner, chat_permission_service, llm, places, weather

logger = logging.getLogger("yatra.chat_plan_agent")

INTENTS = (
    "DRAFT_PLAN", "ADD_SPOT", "REMOVE_SPOT", "RESCHEDULE_SPOT", "CHANGE_TRANSPORT", "HOLD_TICKETS", "RELEASE_TICKETS",
    "UPDATE_DETAILS", "START_APPROVAL", "CAST_VOTE", "FINALIZE_APPROVAL", "PLAN_STATUS", "WEATHER", "OTHER",
)


def _strip_emojis(text: str) -> str:
    return re.sub(r"[\U00010000-\U0010ffff\u2600-\u27BF]", "", text or "").strip()


def _parse_iso_dt(val: Any) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


def _inr(value: Any) -> str:
    return f"INR {float(value or 0):,.0f}"


# ---------------------------------------------------------------------------
# Reading a message
# ---------------------------------------------------------------------------


def _find_clock(text: str) -> Optional[time]:
    """A time of day that is written as one: 4 pm, 16:30. A bare number is not a time."""
    lower = text.lower()
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", lower)
    if m and 1 <= int(m[1]) <= 12 and int(m[2] or 0) < 60:
        return time(int(m[1]) % 12 + (12 if m[3] == "pm" else 0), int(m[2] or 0))
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lower)
    if m:
        return time(int(m[1]), int(m[2]))
    return time(12, 0) if re.search(r"\bnoon\b", lower) else None


def _find_seats(text: str) -> Optional[int]:
    m = re.search(r"\b(\d{1,4})\s*(?:tickets?|seats?|pass(?:es)?|people|persons?)\b", text.lower())
    return int(m[1]) if m and int(m[1]) > 0 else None


def _find_relative_day(text: str, today: date) -> Optional[date]:
    lower = text.lower()
    if re.search(r"\bday after tomorrow\b", lower):
        return today + timedelta(days=2)
    if re.search(r"\btomorrow\b", lower):
        return today + timedelta(days=1)
    return today if re.search(r"\b(?:today|tonight)\b", lower) else None


def _find_day(text: str, snapshot: dict[str, Any]) -> Optional[date]:
    """A calendar date, 'day 2' of the trip, or a weekday inside the trip."""
    exact = ai_planner.parse_prompt_date(text) or _find_relative_day(text, ist_today())
    if exact:
        return exact
    trip = snapshot.get("trip") or {}
    start, end = trip.get("start_date"), trip.get("end_date")
    if not start or not end:
        return None
    return ai_planner.day_of_trip(text, start, end)


_NOT_A_NAME = {
    "remove", "delete", "drop", "move", "shift", "reschedule", "spot", "plan", "from", "the", "this", "copilot", "agent", "leg", "trip",
    "please", "to", "at", "on", "for", "and", "our", "my", "in", "a", "an", "of", "it", "visit", "ticket", "tickets", "seat", "seats", "hold",
    "book", "reserve", "add", "include", "pass", "passes", "entry", "slot", "itinerary", "release", "cancel", "jan", "feb", "am", "pm",
}


def _name_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{2,}", (text or "").lower()) if w not in _NOT_A_NAME}


_KIND_WORDS = (
    (r"\b(?:flight|plane)s?\b", ("FLIGHT",)),
    (r"\b(?:hotel|stay|resort)\b", ("HOTEL",)),
    (r"\b(?:train|car|cab|bus|transfer|taxi)s?\b", ("TRANSFER",)),
)


def _match_leg(text: str, legs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The plan item a message names: by number, by name, else by type when there is only one of that type."""
    lower = (text or "").lower()
    m = re.search(r"(?:\b(?:leg|step|item)\s*#?\s*|#)(\d+)\b", lower)
    if m:
        num = int(m[1])
        return next((l for l in legs if int(l["leg_id"]) == num), None) or next((l for l in legs if int(l["seq"]) == num), None)
    wanted = _name_words(lower)
    scored = sorted(((len(wanted & _name_words(l["title"])), l) for l in legs), key=lambda x: -x[0])
    if scored and scored[0][0] and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    for pattern, kinds in _KIND_WORDS:
        if re.search(pattern, lower):
            same = [l for l in legs if l["kind"] in kinds]
            return same[0] if len(same) == 1 else None
    return None


def _match_hold(text: str, holds: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    active = [h for h in holds if h.get("state") == "HELD"]
    m = re.search(r"#?\b(\d+)\b", text)
    if m:
        found = next((h for h in active if int(h["hold_id"]) == int(m[1])), None)
        if found:
            return found
    wanted = _name_words(text)
    named = [h for h in active if wanted & _name_words(h.get("poi_name") or "")]
    if len(named) == 1:
        return named[0]
    return active[0] if len(active) == 1 else None


def _match_poi(place: str, pois: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """A ticketed place, only when every word used for it belongs to that place."""
    wanted = _name_words(place) - {"mahal", "monument"} or _name_words(place)
    if not wanted:
        return None
    hits = []
    for p in pois:
        name = _name_words(p["name"])
        if wanted <= name | _name_words(p["city"]) and wanted & name:
            hits.append((len(name - wanted), p))
    hits.sort(key=lambda x: x[0])
    return hits[0][1] if hits else None


def _route_by_rules(text: str) -> str:
    lower = text.lower().strip()

    def has(pattern: str) -> bool:
        return bool(re.search(pattern, lower))

    if weather.is_weather_question(text) and has(r"\?|weather|forecast|\bpack\b|\bwear\b|\brain|\bcold\b|\bhot\b"):
        return "WEATHER"
    if has(r"\b(?:finali[sz]e|confirm|lock|finish)\b.*\b(?:plan|approval|vote)\b"):
        return "FINALIZE_APPROVAL"
    if has(r"\b(?:send|put|submit)\b.*\b(?:approval|vote)\b|\bgroup approval\b|\bstart (?:the |a )?vot|\bpropose (?:the |this |our )?plan\b|\bvote on (?:the |this )?plan\b"):
        return "START_APPROVAL"
    if has(r"\b(?:approve|accept|reject|decline)\b.*\b(?:plan|it|this)\b") or has(r"^(?:@\w+\s+)?(?:i |yes,? )?(?:approve|accept|reject|decline)\W*$"):
        return "CAST_VOTE"
    if has(r"\b(?:release|cancel|let go of)\b.*\b(?:tickets?|holds?|seats?)\b"):
        return "RELEASE_TICKETS"
    if has(r"\b(?:remove|delete|drop|skip)\b"):
        return "REMOVE_SPOT"
    if has(r"\b(?:reschedule|move|shift|postpone)\b"):
        return "RESCHEDULE_SPOT"
    if has(r"\b(?:plan|trip) (?:status|cost|summary)\b|\breadiness\b|\bwhat'?s (?:left|missing)\b|\bnext step\b|\bcheck plan\b|\bstatus\b"):
        return "PLAN_STATUS"
    if has(r"\b(?:hold|reserve|book)\b.*\b(?:tickets?|seats?|pass(?:es)?)\b") and not has(r"\badd\b"):
        return "HOLD_TICKETS"
    if has(r"\b(?:tickets?|pass(?:es)?) for\b") and not has(r"\badd\b.*\b(?:to|in)\b.*\bplan\b"):
        return "HOLD_TICKETS"
    if has(r"^(?:@\w+\s+)?(?:please\s+|can you\s+|let'?s\s+)?(?:add|include|schedule)\b"):
        return "ADD_SPOT"
    if ai_planner.infer_transport_mode(text) and has(r"^(?:by|via)\b|\b(?:switch|change|instead|make it|prefer|go|travel)\b") and not has(r"\btrip\b|\bplan\b"):
        return "CHANGE_TRANSPORT"
    if has(r"\bplan\b|\bitinerary\b|\btrip to\b|\bvisit\b|\bfull trip\b"):
        return "DRAFT_PLAN"
    if ai_planner.parse_prompt_budget(text) or ai_planner.parse_prompt_date(text) or (ai_planner.CHEAPER_WORDS.search(text) and "?" not in text):
        return "UPDATE_DETAILS"
    return "OTHER"


_ROUTE_SCHEMA = llm.obj(
    intent=llm.enum(*INTENTS), place=llm.nullable("string"), leg_id=llm.nullable("integer"),
    date=llm.nullable("string"), start_time=llm.nullable("string"), shift_minutes=llm.nullable("integer"),
    seats=llm.nullable("integer"), transport_mode=llm.enum(*ai_planner.MODES, optional=True),
    choice=llm.enum("APPROVE", "REJECT", "ABSTAIN", optional=True),
)

_ROUTE_PROMPT = (
    "You route one message sent to the planning assistant of a group trip. Pick the intent:\n"
    "DRAFT_PLAN: make a new plan, or redo the whole plan. ADD_SPOT: put one place or activity into the plan (also when tickets are mentioned). "
    "REMOVE_SPOT, RESCHEDULE_SPOT: change one item that is in the plan. CHANGE_TRANSPORT: change how the group travels. "
    "HOLD_TICKETS: reserve seats only. RELEASE_TICKETS: give reserved seats back. UPDATE_DETAILS: set the trip's dates or budget. "
    "START_APPROVAL: send the plan for a vote. CAST_VOTE: the sender approves or rejects the plan. FINALIZE_APPROVAL: lock in an approved plan. "
    "PLAN_STATUS: where the plan stands. WEATHER: weather or what to pack or wear. "
    "OTHER: everything else, such as questions, advice, or giving a person a task.\n"
    "Fill the other fields only from what the message says; otherwise null. place: the name of the place or activity in their words. "
    "leg_id: from the plan list. date: YYYY-MM-DD, using the trip dates for 'day 2' or weekdays. start_time: HH:MM, 24-hour. "
    "shift_minutes: how much later (or negative, earlier) to move an item."
)


def _route(text: str, snapshot: dict[str, Any], history: str) -> dict[str, Any]:
    """Pick the intent, then replace every detail the message itself settles, and drop details it does not support."""
    trip = snapshot.get("trip") or {}
    legs = (snapshot.get("active_itinerary") or {}).get("legs") or []
    listing = "\n".join(f"leg_id {l['leg_id']}: {l['kind']} {l['title']}, {fmt_when(l['span_start'])}" for l in legs)
    answer, _ = llm.complete_json(
        _ROUTE_PROMPT,
        f"Today: {ist_today()}\nTrip: {trip.get('title')}, {trip.get('start_date')} to {trip.get('end_date')}\n"
        f"Plan:\n{listing or 'no plan yet'}\nEarlier messages:\n{history or 'none'}\nMessage: {text}",
        _ROUTE_SCHEMA, name="chat_route", timeout=12.0,
    )
    rules = _route_by_rules(text)
    route = answer or {
        "intent": rules, "place": None, "leg_id": None, "date": None, "start_time": None,
        "shift_minutes": None, "seats": None, "transport_mode": None, "choice": None,
    }
    lower = text.lower()
    if rules in ("START_APPROVAL", "FINALIZE_APPROVAL"):
        route["intent"] = rules
    elif rules == "DRAFT_PLAN" and re.search(
        r"\b(?:plan|draft|create|make|build)\s+(?:(?:a|an|the|our|my|us)\s+)?[^.!?\n]*\b(?:trip|itinerary|plan)\b|\bplan\s+(?:a visit|for us)\b",
        lower,
    ):
        route["intent"] = "DRAFT_PLAN"
    # Voting and locking in a plan act in someone's name, so the message itself has to say so.
    if route["intent"] == "CAST_VOTE" and not re.search(r"\b(?:approv\w*|accept\w*|agree\w*|yes|reject\w*|declin\w*|no|abstain|vote)\b", lower):
        route["intent"] = "OTHER"
    if route["intent"] == "FINALIZE_APPROVAL" and rules != "FINALIZE_APPROVAL":
        route["intent"] = "PLAN_STATUS"
    route["date"] = _find_day(text, snapshot)  # "move dinner to 8 pm" names no day, so the day stays as it is
    route["start_time"] = _find_clock(text) or (parse_clock(route["start_time"]) if route["start_time"] and re.search(r"\d", text) else None)
    if route["start_time"] is None:
        route["start_time"] = next((c for w, c in (("sunset", time(16, 0)), ("evening", time(17, 0)), ("morning", time(9, 0))) if w in lower), None)
    said = _find_seats(text)
    route["seats"] = said or (route["seats"] if route["seats"] and str(route["seats"]) in text else None)
    route["transport_mode"] = ai_planner.infer_transport_mode(text)
    if re.search(r"\b(?:reject|decline|no|disagree)\b", lower):
        route["choice"] = "REJECT"
    elif not route["choice"]:
        route["choice"] = "ABSTAIN" if "abstain" in lower else "APPROVE"
    by_id = next((l for l in legs if route["leg_id"] is not None and int(l["leg_id"]) == int(route["leg_id"])), None)
    route["leg"] = _match_leg(text, legs) or by_id
    route["options"] = []
    wanted = _name_words(text)
    if not re.search(r"(?:\b(?:leg|step|item)\s*#?\s*|#)\d", lower) and not route["date"]:
        scores = {int(l["leg_id"]): len(wanted & _name_words(l["title"])) for l in legs}
        top = max(scores.values(), default=0)
        tied = [l for l in legs if top and scores[int(l["leg_id"])] == top]
        if len(tied) > 1:  # "remove the fort" with two forts: ask, don't guess
            route["options"], route["leg"] = tied, None
    return route


def _is_plan_followup(conversation_id: int, message: dict[str, Any]) -> bool:
    """A short 'by plane' or a date, sent right after (or in reply to) something Copilot said."""
    body = (message.get("body") or "").strip()
    if len(body.split()) > 14:
        return False
    if not re.search(r"\b(?:by|via|switch to|make it|change to)\b", body.lower()) and not ai_planner.parse_prompt_date(body):
        return False
    if not (ai_planner.infer_transport_mode(body) or ai_planner.parse_prompt_date(body)):
        return False
    earlier = [m for m in chat_repo.get_recent_messages(conversation_id, limit=8) if int(m["message_id"]) < int(message["message_id"])]
    if not earlier:
        return False
    replied = next((m for m in earlier if m["message_id"] == message.get("reply_to_message_id")), earlier[-1])
    return replied.get("sender_type") == "AGENT"


def _recent_user_text(conversation_id: int, message_id: int, limit: int = 4) -> str:
    recent = chat_repo.get_recent_messages(conversation_id, limit=12)
    said = [m["body"][:300] for m in recent if m["sender_type"] == "USER" and int(m["message_id"]) < int(message_id)]
    return "\n".join(said[-limit:])


# ---------------------------------------------------------------------------
# Answering
# ---------------------------------------------------------------------------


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


class _Turn:
    """One incoming message and what Copilot does with it."""

    def __init__(self, conversation: dict[str, Any], message: dict[str, Any], user_id: int):
        self.conversation, self.message, self.user_id = conversation, message, user_id
        self.conv_id = int(conversation["conversation_id"])
        self.message_id = int(message["message_id"])
        self.text = message.get("body") or ""
        self.trip_id = 0
        self.snapshot: dict[str, Any] = {}
        self.events: list[tuple[str, dict[str, Any]]] = []

    @property
    def itinerary(self) -> Optional[dict[str, Any]]:
        return self.snapshot.get("active_itinerary")

    @property
    def legs(self) -> list[dict[str, Any]]:
        return (self.itinerary or {}).get("legs") or []

    @property
    def member_count(self) -> int:
        return max(1, int(self.snapshot.get("member_count") or 1))

    def refresh(self) -> None:
        self.snapshot = itinerary_repo.get_trip_plan_snapshot(self.trip_id)

    def plan_changed(self) -> None:
        self.refresh()
        self.events.append(("itinerary_updated", {
            "conversation_id": self.conv_id, "trip_id": self.trip_id, "itinerary_id": (self.itinerary or {}).get("itinerary_id"),
        }))

    def _audit(self, classification: str, summary: str, action: str, authorized: bool) -> dict[str, Any]:
        return chat_task_repo.create_agent_audit(
            conversation_id=self.conv_id, trigger_message_id=self.message_id, agent_mode=self.conversation.get("agent_mode", "ACTIVE"),
            classification=classification, summary=summary[:300], action_taken=action,
            authorized_by_user_id=self.user_id if authorized else None,
        )

    def reply(self, body: str, *, classification: str = "PLAN_STATUS", action: str = "ANSWERED", authorized: bool = False) -> dict[str, Any]:
        audit = self._audit(classification, body.split("\n")[0].strip("* "), action, authorized)
        msg = _post_agent_message(
            conversation_id=self.conv_id, body=body, message_type="PLAN_SUMMARY", reply_to_message_id=self.message_id,
            agent_metadata={
                "classification": classification, "trip_id": self.trip_id or None, "audit_id": audit["audit_id"],
                "itinerary_id": (self.itinerary or {}).get("itinerary_id"),
            },
            viewer_user_id=self.user_id,
        )
        return {"agent_message": msg, "proposed_task": None, "plan_action": None, "audit": audit, "events": self.events}

    def propose(self, body: str, **action: Any) -> dict[str, Any]:
        """Post a card that changes nothing until someone confirms it."""
        itinerary_id = (self.itinerary or {}).get("itinerary_id")
        created = chat_plan_repo.create_plan_action(
            conversation_id=self.conv_id, source_message_id=self.message_id, trip_id=self.trip_id,
            itinerary_id=itinerary_id, requested_by_user_id=self.user_id, **action,
        )
        audit = self._audit("PLAN_ACTION", created["title"], "PLAN_ACTION_PROPOSED", False)
        msg = _post_agent_message(
            conversation_id=self.conv_id, body=body, message_type="AGENT_PROPOSAL", reply_to_message_id=self.message_id,
            agent_metadata={
                "classification": "PLAN_ACTION", "plan_action_id": created["action_id"], "trip_id": self.trip_id, "audit_id": audit["audit_id"],
            },
            viewer_user_id=self.user_id,
        )
        chat_plan_repo.update_plan_action(created["action_id"], {"source_message_id": int(msg["message_id"])})
        created = chat_plan_repo.get_plan_action(created["action_id"])
        self.events.append(("plan_action_new", {"conversation_id": self.conv_id, "plan_action": created}))
        return {"agent_message": msg, "proposed_task": None, "plan_action": created, "audit": audit, "events": self.events}


def _budget_text(snapshot: dict[str, Any]) -> str:
    budget = snapshot.get("group_budget_ceiling")
    if not budget:
        return ""
    total = float((snapshot.get("readiness") or {}).get("total_cost_inr") or 0)
    return f" | Budget: {_inr(budget)} ({'Within Budget' if total <= float(budget) else 'Over Budget'})"


def _plan_reply(turn: _Turn, headline: str, notes: list[str] | None = None) -> str:
    itin, r = turn.itinerary or {}, turn.snapshot["readiness"]
    travel = next((l["title"] for l in turn.legs if (l.get("supplier_meta") or {}).get("role") == "outbound"), None)
    hotel = next((l["title"] for l in turn.legs if l["kind"] == "HOTEL"), None)
    todo = [re.sub(r" — .*", "", l["title"]) for l in turn.legs if l["kind"] in ("ATTRACTION", "ACTIVITY")]
    lines = [f"**Plan v{itin['version']} {headline}**"]
    if notes:
        lines.append(f"- Note: {' '.join(notes)}")
    if travel or hotel:
        lines.append("- " + " | ".join(x for x in (travel, hotel) if x))
    if todo:
        lines.append(f"- To do ({len(todo)}): " + ", ".join(todo[:5]) + (f" +{len(todo) - 5} more" if len(todo) > 5 else ""))
    lines.append(
        f"- Est. Total: {_inr(r['total_cost_inr'])} ({_inr(r['total_cost_inr'] / turn.member_count)} each){_budget_text(turn.snapshot)}"
    )
    lines.append(f"- Next: {r['next_step']}")
    return "\n".join(lines)


def _trip_dates_text(trip: dict[str, Any]) -> str:
    return f"{fmt_day(trip['start_date'])} to {fmt_day(trip['end_date'])}"


# ---------------------------------------------------------------------------
# What each intent does
# ---------------------------------------------------------------------------


def _do_draft(turn: _Turn, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    history = _recent_user_text(turn.conv_id, turn.message_id) if not ai_planner.extract_destination(turn.text) else ""
    res = ai_planner.draft_itinerary_with_self_correction(
        trip_id=turn.trip_id, user_id=turn.user_id, prompt=turn.text, history=history, overrides=overrides, whole_plan=True,
    )
    turn.plan_changed()
    return turn.reply(
        _plan_reply(turn, f"Drafted · {res['itinerary']['summary']}", res["notes"]),
        classification="PLAN_DRAFT", action="PLAN_DRAFTED", authorized=True,
    )


def _do_update_details(turn: _Turn) -> dict[str, Any]:
    trip = turn.snapshot["trip"]
    budget = ai_planner.parse_prompt_budget(turn.text)
    day, days = ai_planner.parse_prompt_date(turn.text), ai_planner.parse_prompt_days(turn.text)
    if not (budget or day or days) and turn.legs and ai_planner.CHEAPER_WORDS.search(turn.text):
        return _do_draft(turn, {"kind": "REVISE"})
    if int(trip["organizer_id"]) != turn.user_id:
        raise DomainError("Only the organizer can change the trip's dates or budget.")
    if not (budget or day or days):
        raise DomainError("Tell me the new date or budget, for example: 12 February, budget 50,000.")
    if budget:
        if ai_planner.PER_PERSON_WORDS.search(turn.text):
            budget *= turn.member_count
        trip_repo.update_trip(turn.trip_id, {"group_budget_inr": budget})
    if (day or days) and turn.legs:
        # The plan's bookings belong to the old dates, so new dates need a new draft.
        first = (turn.legs[0].get("supplier_meta") or {})
        return _do_draft(turn, {
            "kind": "NEW", "start_date": day or trip["start_date"], "days": days,
            "destination": ai_planner.trip_destination(trip, turn.itinerary), "transport_mode": first.get("mode"),
        })
    if day or days:
        start = day or trip["start_date"]
        end = start + timedelta(days=(days - 1) if days else (trip["end_date"] - trip["start_date"]).days)
        ai_planner.check_trip_dates(start, end)
        trip_repo.update_trip(turn.trip_id, {"start_date": start, "end_date": end})
    turn.plan_changed()
    trip = turn.snapshot["trip"]
    if turn.legs:
        return turn.reply(_plan_reply(turn, "Budget Updated"), action="PLAN_PREFERENCES_UPDATED", authorized=True)
    return turn.reply(
        f"**Trip Updated**\n- Dates: {_trip_dates_text(trip)}\n- Budget: {_inr(turn.snapshot.get('group_budget_ceiling'))} for the group\n"
        "- Next: Tell me where you want to go and I'll draft a plan.",
        action="PLAN_PREFERENCES_UPDATED", authorized=True,
    )


def _do_change_transport(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    mode = route["transport_mode"]
    if mode not in ai_planner.MODES:
        raise DomainError("How would you like to travel: flight, train, bus or car?")
    if not turn.legs:
        return _do_draft(turn)
    label = ai_planner.MODE_LABEL[mode]
    itinerary_id = int(turn.itinerary["itinerary_id"])
    if turn.itinerary["status"] == "DRAFT":
        dropped = ai_planner.change_transport(turn.trip_id, itinerary_id, mode)["dropped"]
        turn.plan_changed()
        notes = [f"No time left for: {', '.join(dropped)}."] if dropped else None
        return turn.reply(_plan_reply(turn, f"Updated · Going by {label}", notes), classification="PLAN_DRAFT", action="TRANSPORT_UPDATED", authorized=True)
    legs = ai_planner.preview_transport(ai_planner.load_context(turn.trip_id), turn.itinerary, mode)
    if not legs:
        raise DomainError("Nobody in the group needs to travel to get there.")
    cost = sum(l["est_cost_inr"] for l in legs)
    return turn.propose(
        f"**Transport Update Proposal**\n- New: {legs[0]['title']}{f' and {len(legs) - 1} more' if len(legs) > 1 else ''}\n"
        f"- Est Cost: {_inr(cost)} ({turn.member_count} members)\n- This reopens the plan, so everyone votes again.",
        action_type="CHANGE_TRANSPORT", title=f"Switch transport to {label.lower()}", summary=f"{label} · {_inr(cost)}", payload={"mode": mode},
    )


def _pick_slot(turn: _Turn, poi: dict[str, Any], route: dict[str, Any], seats: int, *, planned: bool) -> dict[str, Any]:
    """`planned`: prefer the visit already in the plan (holding seats) or avoid it (adding a stop).

    A slot for exactly this place on the trip, on the asked day and near the asked time. Raises with the reason if there is none."""
    trip = turn.snapshot["trip"]
    start, end, day = trip["start_date"], trip["end_date"], route["date"]
    if day and not start <= day <= end:
        raise DomainError(f"{fmt_day(day)} is outside this trip ({_trip_dates_text(trip)}), so I haven't picked tickets for {poi['name']}.")
    slots = [s for s in ai_planner.list_window_slots(start, end) if int(s["poi_id"]) == int(poi["poi_id"])]
    destination = ai_planner.trip_destination(trip, turn.itinerary)
    if destination and not places.same_place(poi["city"], destination):
        raise DomainError(f"{poi['name']} is in {poi['city']}, but this trip goes to {destination}.")
    if not slots:
        raise DomainError(f"There are no {poi['name']} tickets on sale between {_trip_dates_text(trip)}.")
    on_day = [s for s in slots if not day or s["window_start"].astimezone(IST).date() == day]
    if not on_day:
        others = ", ".join(dict.fromkeys(fmt_day(s["window_start"]) for s in slots))
        raise DomainError(f"{poi['name']} has no tickets on {fmt_day(day)}. Dates on this trip: {others}.")
    roomy = [s for s in on_day if int(s["seats_remaining"]) >= seats]
    if not roomy:
        most = max(int(s["seats_remaining"]) for s in on_day)
        raise DomainError(f"{seats} seats is too many for {poi['name']}: the most left in one slot is {most}.")
    windows = ai_planner.plan_windows(trip, turn.legs)

    def cost(slot: dict[str, Any]) -> tuple:
        clock = slot["window_start"].astimezone(IST)
        off = abs((clock.hour * 60 + clock.minute) - (route["start_time"].hour * 60 + route["start_time"].minute)) if route["start_time"] else 0
        there = any(lo <= slot["window_start"] and slot["window_end"] <= hi for lo, hi in windows)
        clash = any(
            l["span_start"] < slot["window_end"] and l["span_end"] > slot["window_start"] and l.get("slot_id") != slot["slot_id"] for l in turn.legs
        )
        in_plan = any(l.get("slot_id") and int(l["slot_id"]) == int(slot["slot_id"]) for l in turn.legs)
        return (off, in_plan != planned, not there, clash, slot["window_start"])

    best = min(roomy, key=cost)
    if not planned and any(l.get("slot_id") and int(l["slot_id"]) == int(best["slot_id"]) for l in turn.legs):
        raise DomainError(f"{poi['name']} at {fmt_when(best['window_start'])} is already in the plan. Name another day or time to add a second visit.")
    return best


def _wanted_place(turn: _Turn, route: dict[str, Any]) -> Optional[dict[str, Any]]:
    pois = inventory_repo.list_pois()
    if route["place"]:
        poi = _match_poi(route["place"], pois)
        if poi:
            return poi
    # The place as written, without the date, time, count and command words around it.
    words = re.sub(r"@\w+|\d+(?:st|nd|rd|th)?|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", " ", turn.text, flags=re.I)
    return _match_poi(words, pois)


def _do_add(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    poi = _wanted_place(turn, route)
    if (turn.itinerary or {}).get("status") == "CONFIRMED":
        raise ConflictError("This plan is already booked, so I can't add to it.")
    if poi:
        seats = route["seats"] or turn.member_count
        slot = _pick_slot(turn, poi, route, seats, planned=False)
        busy = next((l for l in turn.legs if l["span_start"] < slot["window_end"] and l["span_end"] > slot["window_start"]), None)
        if busy:
            raise DomainError(
                f"{poi['name']} at {fmt_when(slot['window_start'])} clashes with '{busy['title']}'. "
                f"Say 'remove leg {busy['seq']}' first, or name another day or time."
            )
        cost = float(slot["price_inr"]) * seats
        title = f"{poi['name']} — {slot['circuit']}"[:170]
        return turn.propose(
            f"**Add Spot Proposal**\n- Place: {title}\n- Time: {fmt_when(slot['window_start'])} | Est: {_inr(cost)}\n"
            f"- Tickets: Hold {seats} seats ({slot['seats_remaining']} left)",
            action_type="ADD_SPOT", title=f"Add {title[:80]}", summary=f"{fmt_when(slot['window_start'])} · {_inr(cost)}",
            poi_id=int(poi["poi_id"]), slot_id=int(slot["slot_id"]),
            payload={
                "kind": "ATTRACTION", "title": title, "span_start": slot["window_start"].isoformat(), "span_end": slot["window_end"].isoformat(),
                "est_cost_inr": cost, "seats": seats, "hold_tickets": True,
                "supplier_meta": {"circuit": slot["circuit"], "seats": seats, "price_source": "ticket_price", "destination": poi["city"]},
            },
        )
    if not turn.legs and not ai_planner.trip_destination(turn.snapshot["trip"], None):
        raise DomainError("There is no plan to add to yet. Tell me the city first, for example: plan a trip to Udaipur.")
    leg = ai_planner.resolve_addition(ai_planner.load_context(turn.trip_id), turn.legs, turn.text)
    leg.pop("engine")
    moved = leg.pop("moved", None)
    if leg.get("slot_id"):  # the model spotted a ticketed place that the name match missed
        found = next(p for p in inventory_repo.list_pois() if int(p["poi_id"]) == int(leg["poi_id"]))
        return _do_add(turn, {**route, "place": found["name"]})
    estimate = f"about {_inr(leg['est_cost_inr'])} (an estimate)" if leg["est_cost_inr"] else "no cost added"
    return turn.propose(
        f"**Add Spot Proposal**\n- Place: {leg['title']}\n- Time: {fmt_when(leg['start'])} | {estimate}\n"
        + (f"- {moved}\n" if moved else "") + "- No tickets needed or sold here",
        action_type="ADD_SPOT", title=f"Add {leg['title'][:80]}", summary=f"{fmt_when(leg['start'])} · {estimate}",
        payload={
            "kind": leg["kind"], "title": leg["title"], "span_start": leg["start"].isoformat(), "span_end": leg["end"].isoformat(),
            "est_cost_inr": leg["est_cost_inr"], "seats": turn.member_count, "hold_tickets": False, "supplier_meta": leg["supplier_meta"],
        },
    )


def _do_hold(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    poi = _wanted_place(turn, route)
    if not poi:
        trip = turn.snapshot["trip"]
        names = list(dict.fromkeys(s["poi_name"] for s in ai_planner.list_window_slots(trip["start_date"], trip["end_date"])))
        dest = ai_planner.trip_destination(trip, turn.itinerary)
        near = [p["name"] for p in inventory_repo.list_pois() if p["name"] in names and (not dest or places.same_place(p["city"], dest))]
        raise DomainError(
            "I don't have tickets for that place. " + (f"On this trip I can hold tickets for: {', '.join(near)}." if near else "Name a monument on your trip.")
        )
    seats = route["seats"] or turn.member_count
    slot = _pick_slot(turn, poi, route, seats, planned=True)
    cost = float(slot["price_inr"]) * seats
    leg = next((l for l in turn.legs if l.get("slot_id") and int(l["slot_id"]) == int(slot["slot_id"])), None)
    return turn.propose(
        f"**Ticket Hold Proposal**\n- Spot: {poi['name']} ({slot['circuit']})\n- Time: {fmt_when(slot['window_start'])}\n"
        f"- Seats: {seats} ({slot['seats_remaining']} left) | Cost: {_inr(cost)}",
        action_type="HOLD_TICKETS", title=f"Hold {seats} tickets · {poi['name'][:60]}", summary=f"{fmt_when(slot['window_start'])} · {_inr(cost)}",
        target_leg_id=int(leg["leg_id"]) if leg else None, poi_id=int(poi["poi_id"]), slot_id=int(slot["slot_id"]),
        payload={"seats": seats, "est_cost_inr": cost},
    )


def _do_release(turn: _Turn) -> dict[str, Any]:
    holds = [h for h in turn.snapshot.get("holds") or [] if h.get("state") == "HELD"]
    if not holds:
        raise DomainError("There are no held tickets to release.")
    hold = _match_hold(turn.text, holds)
    if not hold:
        raise DomainError("Which hold? " + ", ".join(f"#{h['hold_id']} {h.get('poi_name')} ({h['seats']} seats)" for h in holds))
    return turn.propose(
        f"**Release Ticket Hold**\n- Hold #{hold['hold_id']}: {hold.get('poi_name', 'Ticket')} ({hold['seats']} seats)",
        action_type="RELEASE_TICKETS", title=f"Release {hold['seats']} tickets · {hold.get('poi_name', 'Slot')}", summary=f"Hold #{hold['hold_id']}",
        hold_id=int(hold["hold_id"]), slot_id=int(hold["slot_id"]), payload={"hold_id": int(hold["hold_id"]), "seats": int(hold["seats"])},
    )


def _need_leg(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    if not turn.legs:
        raise DomainError("There is no plan yet, so there is nothing to change.")
    if route.get("options"):
        choices = " or ".join(f"'{l['title']}' (say 'leg {l['seq']}')" for l in route["options"][:4])
        raise DomainError(f"Which one do you mean: {choices}?")
    if not route["leg"]:
        items = ", ".join(f"{l['seq']}. {re.sub(r' — .*', '', l['title'])}" for l in turn.legs[:10])
        raise DomainError(f"I couldn't tell which item you mean. The plan has: {items}. You can say 'leg 3'.")
    return route["leg"]


def _do_remove(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    leg = _need_leg(turn, route)
    return turn.propose(
        f"**Remove Spot Proposal**\n- Spot: {leg['title']}, {fmt_when(leg['span_start'])}\n- Any ticket hold for it is released too",
        action_type="REMOVE_SPOT", title=f"Remove {leg['title'][:75]}", summary=f"{leg['kind']} · {_inr(leg['est_cost_inr'])}",
        target_leg_id=int(leg["leg_id"]), payload={"leg_id": int(leg["leg_id"]), "title": leg["title"]},
    )


def _do_reschedule(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    leg = _need_leg(turn, route)
    if leg.get("slot_id"):
        raise DomainError(
            f"'{leg['title']}' has a fixed ticket time ({fmt_when(leg['span_start'])}). Remove it, then ask me to add it on the day and time you want."
        )
    old = leg["span_start"].astimezone(IST)
    if route["date"] or route["start_time"]:
        start = at_ist(route["date"] or old.date(), route["start_time"] or old.time())
    else:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?)\b", turn.text.lower())
        minutes = (float(m[1]) * (60 if m[2].startswith("h") else 1) * (-1 if "earlier" in turn.text.lower() else 1)) if m else None
        if minutes is None:
            raise DomainError(f"When should '{leg['title']}' be instead? For example: move it to 4 pm.")
        start = old + timedelta(minutes=minutes)
    trip = turn.snapshot["trip"]
    if not trip["start_date"] <= start.date() <= trip["end_date"]:
        raise DomainError(f"{fmt_day(start)} is outside this trip ({_trip_dates_text(trip)}).")
    end = start + (leg["span_end"] - leg["span_start"])
    people = {int(p["user_id"]) for p in leg["participants"]}
    busy = next((l for l in turn.legs if l["leg_id"] != leg["leg_id"] and l["span_start"] < end and l["span_end"] > start
                 and people & {int(p["user_id"]) for p in l["participants"]}), None)
    if busy:
        raise DomainError(f"{fmt_when(start)} clashes with '{busy['title']}'. Name another time, or move or remove that first.")
    return turn.propose(
        f"**Reschedule Proposal**\n- Spot: {leg['title']}\n- From {fmt_when(leg['span_start'])} to {fmt_when(start)}",
        action_type="RESCHEDULE_SPOT", title=f"Reschedule {leg['title'][:70]}", summary=f"{fmt_when(start)} to {end.astimezone(IST):%H:%M}",
        target_leg_id=int(leg["leg_id"]), payload={"leg_id": int(leg["leg_id"]), "span_start": start.isoformat(), "span_end": end.isoformat()},
    )


def _do_finalize(turn: _Turn) -> dict[str, Any]:
    if int(turn.snapshot["trip"]["organizer_id"]) != turn.user_id:
        raise DomainError("Only the trip organizer can finish the vote.", status_code=403)
    r = turn.snapshot["readiness"]
    if not r["quorum_met"]:
        return turn.reply(f"**Not Ready to Confirm**\n- Approvals: {r['approve_count']} of {r['required_votes']} needed\n- Next: {r['next_step']}")
    return turn.propose(
        f"**Confirm Plan Approval**\n- Approvals: {r['approve_count']} of {r['required_votes']} needed\n- Confirm to lock in this plan",
        action_type="FINALIZE_APPROVAL", title="Finalize Group Plan Approval", summary=f"{r['approve_count']} of {r['member_count']} members approved.",
        proposal_id=int(turn.snapshot["active_proposal"]["proposal_id"]), payload={"itinerary_id": int(turn.itinerary["itinerary_id"])},
    )


def _do_weather(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    trip = turn.snapshot["trip"]
    named = places.find_known_city(turn.text)
    city = places.DESTINATIONS[named]["name"] if named else ai_planner.trip_destination(trip, turn.itinerary)
    if not city:
        raise DomainError("Which city's weather would you like?")
    start, end = (route["date"], route["date"]) if route["date"] else (trip["start_date"], trip["end_date"])
    facts = weather.trip_weather(city, start, end)
    if not facts:
        raise DomainError(f"I couldn't get the weather for {city} just now. Please try again in a minute.")
    pack = "warm layers for mornings and evenings" if facts["low_c"] < 15 else "light clothes and sun protection" if facts["high_c"] >= 30 else "light clothes and a thin jacket"
    if facts["rain_mm"] >= 5:
        pack += ", plus an umbrella"
    basis = "Live forecast" if facts["is_forecast"] else "Too early for a forecast; this is what the same dates were like in an earlier year"
    when = fmt_day(start) if start == end else f"{fmt_day(start)} to {fmt_day(end)}"
    return turn.reply(
        f"**{facts['city']} · {when}**\n- {facts['low_c']} to {facts['high_c']} C, {facts['rain_mm']:g} mm rain\n- Pack: {pack}\n- {basis}",
        classification="WEATHER", action="WEATHER_REPORTED",
    )


def _do_vote(turn: _Turn, route: dict[str, Any]) -> dict[str, Any]:
    proposal = turn.snapshot.get("active_proposal")
    if not proposal:
        raise DomainError("This plan isn't up for a vote yet. Say 'send for approval' to start one.")
    res = vote_plan_in_chat(turn.conv_id, int(proposal["proposal_id"]), turn.user_id, route["choice"], reply_to_message_id=turn.message_id)
    turn.events.extend(res["events"])
    turn.refresh()
    if res["agent_message"]:
        return {"agent_message": res["agent_message"], "proposed_task": None, "plan_action": None, "audit": res["audit"], "events": turn.events}
    r = turn.snapshot["readiness"]
    return turn.reply(
        f"**Vote Recorded · {route['choice'].title()}**\n- Approvals: {r['approve_count']} of {r['required_votes']} needed\n- Next: {r['next_step']}",
        classification="GROUP_VOTE", action="VOTE_RECORDED",
    )


def _do_start_vote(turn: _Turn) -> dict[str, Any]:
    res = propose_plan_in_chat(turn.conv_id, turn.user_id, reply_to_message_id=turn.message_id)
    return {
        "agent_message": res["agent_message"], "proposed_task": None, "plan_action": None, "audit": res["audit"], "events": turn.events + res["events"],
    }


def _do_status(turn: _Turn) -> dict[str, Any]:
    if not turn.legs:
        budget = turn.snapshot.get("group_budget_ceiling")
        return turn.reply(
            f"**Plan Status · Not Started**\n- Trip: {_trip_dates_text(turn.snapshot['trip'])}" + (f" | Budget: {_inr(budget)}" if budget else "")
            + "\n- Next: Ask `@copilot plan a trip to <city>`"
        )
    r = turn.snapshot["readiness"]
    body = _plan_reply(turn, f"· {turn.itinerary['status']}")
    votes = f"- Votes: {r['approve_count']} of {r['required_votes']} needed | Tickets Held: {r['active_holds_count']}\n"
    head, _, tail = body.rpartition("- Next:")
    return turn.reply(f"{head}{votes}- Next:{tail}")


def handle_plan_message(
    *,
    conversation: dict[str, Any],
    message: dict[str, Any],
    sender_user_id: int,
    sender_name: str,
    explicit_invoke: bool,
) -> Optional[dict[str, Any]]:
    """Answer a planning message, or return None to leave it to the general assistant."""
    if conversation.get("kind") == "DIRECT":
        return None
    turn = _Turn(conversation, message, int(sender_user_id))
    if not explicit_invoke and not _is_plan_followup(turn.conv_id, message):
        return None
    # "Assign X to Arya" is a job for a person, not a change to the plan.
    if re.search(r"\b(?:assign(?:ed)?\b.*\bto|responsible\s+for|owner\s+for|remind)\b", turn.text.lower()):
        return None

    linked = conversation.get("trip_id")
    if linked:
        turn.trip_id = int(linked)
        turn.refresh()
    history = _recent_user_text(turn.conv_id, turn.message_id)
    route = _route(turn.text, turn.snapshot, history)
    intent = route["intent"]
    if intent == "OTHER":
        return None
    if not linked:
        # A chat becomes a trip only when someone asks for something a trip is needed for.
        if intent not in ("DRAFT_PLAN", "UPDATE_DETAILS", "ADD_SPOT", "CHANGE_TRANSPORT", "WEATHER", "PLAN_STATUS"):
            return None
        turn.trip_id = trip_repo.ensure_trip_for_conversation(conversation, turn.user_id)
        conversation["trip_id"] = turn.trip_id
        turn.events.append(("conversation_updated", {"conversation_id": turn.conv_id, "trip_id": turn.trip_id}))
        turn.refresh()

    try:
        if intent == "DRAFT_PLAN":
            return _do_draft(turn)
        if intent == "UPDATE_DETAILS":
            return _do_update_details(turn)
        if intent == "CHANGE_TRANSPORT":
            return _do_change_transport(turn, route)
        if intent == "ADD_SPOT":
            return _do_add(turn, route)
        if intent == "HOLD_TICKETS":
            return _do_hold(turn, route)
        if intent == "RELEASE_TICKETS":
            return _do_release(turn)
        if intent == "REMOVE_SPOT":
            return _do_remove(turn, route)
        if intent == "RESCHEDULE_SPOT":
            return _do_reschedule(turn, route)
        if intent == "START_APPROVAL":
            return _do_start_vote(turn)
        if intent == "CAST_VOTE":
            return _do_vote(turn, route)
        if intent == "FINALIZE_APPROVAL":
            return _do_finalize(turn)
        if intent == "WEATHER":
            return _do_weather(turn, route)
        return _do_status(turn)
    except (DomainError, ConflictError, NotFoundError) as exc:
        # A refusal is an answer: say why, in the chat.
        return turn.reply(f"**I Couldn't Do That**\n- {exc.message}", action="REFUSED")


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

    if action["action_type"] == "FINALIZE_APPROVAL":
        trip = trip_repo.get_trip_detail(int(action["trip_id"]))["trip"]
        if int(trip["organizer_id"]) != actor_user_id:
            raise DomainError("Only the trip organizer can finish the vote.", status_code=403)

    is_privileged = chat_permission_service.get_role_rank(member.get("role")) >= chat_permission_service.ROLE_RANK["MODERATOR"]
    is_requester = action.get("requested_by_user_id") and int(action["requested_by_user_id"]) == int(actor_user_id)
    if not (is_privileged or is_requester):
        raise DomainError("Only a group owner, admin, moderator or the person who asked can confirm this.", 403)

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

            trip = trip_repo.get_trip_detail(trip_id)["trip"]
            s_start = span_start or _parse_iso_dt(payload.get("span_start")) or at_ist(trip["start_date"], time(10, 0))
            s_end = span_end or _parse_iso_dt(payload.get("span_end")) or (s_start + timedelta(hours=2))
            if s_end <= s_start:
                raise DomainError("The end time must be after the start time.")
            if not trip["start_date"] <= s_start.astimezone(IST).date() <= trip["end_date"]:
                raise DomainError("That time is outside the trip dates.")
            if action.get("slot_id") and (s_start != _parse_iso_dt(payload["span_start"]) or s_end != _parse_iso_dt(payload["span_end"])):
                raise ConflictError("These tickets are for a fixed time, so the time can't be changed.")

            p_ids = [int(m["user_id"]) for m in trip_repo.get_trip_detail(trip_id)["members"]]
            for attempt in range(1, 5):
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
                        supplier_meta={**(payload.get("supplier_meta") or {}), "source_plan_action_id": action_id},
                        participant_ids=p_ids,
                    )
                    break
                except psycopg.errors.ExclusionViolation:
                    # Something else took that time since the card was made. Untimed activities can move; tickets cannot.
                    if action.get("slot_id") or not auto_resolve_conflict or attempt == 4:
                        raise
                    legs = itinerary_repo.get_itinerary(int(itin_id))["legs"]
                    free = ai_planner._first_gap(legs, ai_planner.plan_windows(trip, legs), s_start, s_end - s_start)
                    if not free:
                        raise
                    s_start, s_end = free, free + (s_end - s_start)

            want_hold = hold_tickets if hold_tickets is not None else bool(payload.get("hold_tickets"))
            if want_hold and action.get("slot_id"):
                seat_cnt = int(seats or payload.get("seats") or max(1, len(p_ids)))
                try:
                    created_hold = inventory_repo.create_hold(int(action["slot_id"]), seat_cnt, int(created_leg["leg_id"]))
                except Exception:
                    # No tickets, no stop: don't leave a visit in the plan that nobody can enter.
                    itinerary_repo.delete_leg(int(created_leg["leg_id"]))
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
            updated_itin = ai_planner.change_transport(trip_id, int(action["itinerary_id"]), payload["mode"])
            updated_action = chat_plan_repo.get_plan_action(action_id)
            events.append(("itinerary_updated", {"conversation_id": conv_id, "trip_id": trip_id, "itinerary_id": int(updated_itin["itinerary_id"])}))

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
    version = (refreshed.get("active_itinerary") or {}).get("version", "")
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
                f"**Group Vote Open · Plan v{version}**\n"
                f"- Approvals: {approve_cnt} of {refreshed['readiness']['required_votes']} needed ({m_cnt} members can vote)\n"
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
    app_cnt = r.get("approve_count", 0)

    voter_name = (member or {}).get("full_name") or "Member"
    audit = chat_task_repo.create_agent_audit(
        conversation_id=conversation_id,
        trigger_message_id=reply_to_message_id,
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="GROUP_VOTE",
        summary=f"{voter_name} voted {choice} ({app_cnt}/{m_cnt}).",
        action_taken="VOTE_RECORDED",
        authorized_by_user_id=actor_user_id,
    )
    # Only post when enough members approved or someone rejected, so votes don't flood the chat
    agent_msg = None
    if (r.get("quorum_met") and choice == "APPROVE") or choice == "REJECT":
        agent_msg = _post_agent_message(
            conversation_id=conversation_id,
            body=(
                f"**Vote Recorded · {voter_name}: {choice}**\n"
                f"- Approvals: {app_cnt} of {r['required_votes']} needed\n"
                f"- Next: {r['next_step']}"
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
    if int(snapshot["trip"]["organizer_id"]) != actor_user_id:
        raise DomainError("Only the trip organizer can finish the vote.", status_code=403)
    target_itin_id = itinerary_id or (snapshot.get("active_itinerary") or {}).get("itinerary_id")
    if not target_itin_id:
        raise NotFoundError("No itinerary found for this trip.")

    r = snapshot.get("readiness") or {}
    if not r.get("quorum_met"):
        raise ConflictError(f"{r.get('approve_count', 0)} of the {r.get('required_votes', 1)} approvals needed are in. {r.get('next_step', '')}")

    approved = voting_repo.approve_itinerary(int(target_itin_id), actor_user_id, trip_id=trip_id)
    if not approved:
        raise NotFoundError("Itinerary not found for this trip.")
    audit = chat_task_repo.create_agent_audit(
        conversation_id=conversation_id,
        trigger_message_id=None,
        agent_mode=conv.get("agent_mode", "ACTIVE"),
        classification="GROUP_VOTE",
        summary=f"Itinerary #{target_itin_id} approved ({r['approve_count']} of {r['member_count']} members).",
        action_taken="ITINERARY_APPROVED",
        authorized_by_user_id=actor_user_id,
    )
    agent_msg = _post_agent_message(
        conversation_id=conversation_id,
        body=(
            f"**Plan Approved · {r['approve_count']} of {r['member_count']} Members**\n"
            f"- The plan is locked in\n"
            f"- Next: Pay your share or book in Bookings"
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
