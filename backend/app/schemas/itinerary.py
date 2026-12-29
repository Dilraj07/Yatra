from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ItineraryCreate(BaseModel):
    trip_id: int = Field(gt=0)
    summary: str = ""


class LegCreate(BaseModel):
    poi_id: Optional[int] = None
    slot_id: Optional[int] = None
    kind: Literal["FLIGHT", "HOTEL", "ATTRACTION", "TRANSFER", "ACTIVITY"]
    title: str = Field(min_length=2, max_length=180)
    span_start: datetime
    span_end: datetime
    est_cost_inr: float = Field(default=0, ge=0)
    participant_ids: list[int] = Field(default_factory=list)
    supplier_meta: dict[str, Any] = Field(default_factory=dict)
    # A real flight or stay takes the place of the estimated one instead of sitting next to it.
    replace_estimate: bool = False


class LegUpdate(BaseModel):
    poi_id: Optional[int] = None
    slot_id: Optional[int] = None
    kind: Optional[Literal["FLIGHT", "HOTEL", "ATTRACTION", "TRANSFER", "ACTIVITY"]] = None
    title: Optional[str] = Field(default=None, min_length=2, max_length=180)
    span_start: Optional[datetime] = None
    span_end: Optional[datetime] = None
    est_cost_inr: Optional[float] = Field(default=None, ge=0)
    supplier_meta: Optional[dict[str, Any]] = None


class ParticipantAdd(BaseModel):
    user_id: int = Field(gt=0)


class AIDraftRequest(BaseModel):
    trip_id: int = Field(gt=0)
    prompt: str = Field(min_length=5)
    inject_overlap_test: bool = False
