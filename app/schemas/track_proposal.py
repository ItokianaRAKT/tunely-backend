from datetime import datetime

from pydantic import BaseModel, ConfigDict


class TrackProposalCreate(BaseModel):
    title: str
    artist: str = ""
    youtube_id: str = ""
    # Official duration (e.g. iTunes trackTimeMillis) used to pick the right
    # YouTube result; optional so manual proposals keep working.
    duration_seconds: int | None = None


class TrackProposal(BaseModel):
    id: int
    room_id: int
    title: str
    artist: str
    youtube_id: str
    duration_seconds: int | None = None
    vote_count: int
    proposed_by: int
    status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
