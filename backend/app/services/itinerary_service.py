from typing import Any

from app.core.exceptions import ConflictError, DomainError, NotFoundError
from app.repositories import expense_repo, itinerary_repo
from app.services import ai_planner
from app.schemas.itinerary import ItineraryCreate, LegCreate, LegUpdate, ParticipantAdd


def create_itinerary(payload: ItineraryCreate) -> dict[str, Any]:
    return itinerary_repo.create_itinerary(payload.trip_id, payload.summary.strip())


def _all_member_ids(itinerary_id: int) -> list[int]:
    """Activities are for the whole group unless specific people are chosen."""
    itin = itinerary_repo.get_itinerary(itinerary_id)
    return expense_repo.list_trip_member_ids(int(itin["trip_id"])) if itin else []


def add_leg(itinerary_id: int, payload: LegCreate) -> dict[str, Any]:
    if payload.span_end <= payload.span_start:
        raise DomainError("span_end must be after span_start")
    if payload.replace_estimate:
        people = payload.participant_ids or _all_member_ids(itinerary_id)
        if payload.kind == "FLIGHT" and payload.supplier_meta.get("role") in ("outbound", "return"):
            plan = ai_planner.use_live_flight(itinerary_id, {
                "kind": "FLIGHT", "title": payload.title.strip(), "start": payload.span_start, "end": payload.span_end,
                "est_cost_inr": payload.est_cost_inr, "supplier_meta": payload.supplier_meta,
            }, people)
            return {"itinerary_id": itinerary_id, "dropped": plan["dropped"]}
        if payload.kind == "HOTEL":
            stays = [l for l in (itinerary_repo.get_itinerary(itinerary_id) or {}).get("legs", []) if l["kind"] == "HOTEL"]
            if len(stays) == 1:  # keep the check-in time, which already fits the plan
                return {**update_leg(int(stays[0]["leg_id"]), LegUpdate(
                    title=payload.title.strip(), est_cost_inr=payload.est_cost_inr, supplier_meta=payload.supplier_meta,
                )), "dropped": []}
    return itinerary_repo.add_leg_with_participants(
        itinerary_id=itinerary_id,
        poi_id=payload.poi_id,
        slot_id=payload.slot_id,
        kind=payload.kind,
        title=payload.title.strip(),
        span_start=payload.span_start,
        span_end=payload.span_end,
        est_cost_inr=payload.est_cost_inr,
        supplier_meta=payload.supplier_meta,
        participant_ids=payload.participant_ids or _all_member_ids(itinerary_id),
    )


def update_leg(leg_id: int, payload: LegUpdate) -> dict[str, Any]:
    existing = itinerary_repo.get_leg(leg_id)
    if not existing:
        raise NotFoundError(f"Itinerary leg {leg_id} not found")
    itin = itinerary_repo.get_itinerary(int(existing["itinerary_id"]))
    if itin and itin.get("status") == "CONFIRMED":
        raise ConflictError("Confirmed itinerary legs cannot be modified.")
    fields = payload.model_dump(exclude_unset=True)
    new_start = fields.get("span_start") or existing.get("span_start")
    new_end = fields.get("span_end") or existing.get("span_end")
    if new_start and new_end and new_end <= new_start:
        raise DomainError("span_end must be after span_start")
    updated = itinerary_repo.update_leg(leg_id, fields)
    if not updated:
        raise NotFoundError(f"Itinerary leg {leg_id} not found")
    return updated


def delete_leg(leg_id: int) -> dict[str, Any]:
    existing = itinerary_repo.get_leg(leg_id)
    if not existing:
        raise NotFoundError(f"Itinerary leg {leg_id} not found")
    itin = itinerary_repo.get_itinerary(int(existing["itinerary_id"]))
    if itin and itin.get("status") == "CONFIRMED":
        raise ConflictError("Confirmed itinerary legs cannot be removed.")
    deleted = itinerary_repo.delete_leg(leg_id)
    if not deleted:
        raise NotFoundError(f"Itinerary leg {leg_id} not found")
    return deleted


def add_participant(leg_id: int, payload: ParticipantAdd) -> dict[str, Any]:
    return itinerary_repo.add_leg_participant(leg_id, payload.user_id)
