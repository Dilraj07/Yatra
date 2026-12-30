from fastapi import APIRouter, Depends

from app.core.db import get_pg_conn
from app.core.exceptions import NotFoundError
from app.core.security import get_current_user
from app.schemas.voting import ProposalCreate, VoteCast
from app.services import trip_service, voting_service

router = APIRouter(prefix="/api/voting", tags=["4.0 Proposals & Quorum Voting"])


@router.get("/trip/{trip_id}")
def list_proposals(trip_id: int, user: dict = Depends(get_current_user)):
    trip_service.require_trip_member(trip_id, user)
    return voting_service.list_proposals(trip_id)


@router.post("/proposals", status_code=201)
def create_proposal(payload: ProposalCreate, current_user: dict = Depends(get_current_user)):
    user_id = trip_service.require_itinerary_member(payload.itinerary_id, current_user, trip_id=payload.trip_id)
    return voting_service.create_proposal(user_id, payload)


@router.post("/proposals/{proposal_id}/vote")
def cast_vote(proposal_id: int, payload: VoteCast, current_user: dict = Depends(get_current_user)):
    with get_pg_conn() as conn:
        proposal = conn.execute("SELECT trip_id FROM proposal WHERE proposal_id = %s", (proposal_id,)).fetchone()
    if not proposal:
        raise NotFoundError("Proposal not found.")
    user_id = trip_service.require_trip_member(proposal["trip_id"], current_user)
    return voting_service.cast_vote(proposal_id, user_id, payload)


@router.post("/itineraries/{itinerary_id}/approve")
def approve_itinerary(itinerary_id: int, user: dict = Depends(get_current_user)):
    user_id = trip_service.require_itinerary_member(itinerary_id, user)
    return voting_service.approve_itinerary(itinerary_id, user_id)
