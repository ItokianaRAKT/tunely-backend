from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


class RoomParticipant(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    username: str
    role: str
    user_id: Optional[str] = None


class RoomCreate(BaseModel):
    name: str


class HostTransfer(BaseModel):
    username: str


class Room(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str
    is_active: bool
    host_id: Optional[str] = None
    player_user_id: Optional[str] = None
    mode: str
    is_playing: bool
    start_at: Optional[int] = None
    paused_at_position: float


class RoomDetail(Room):
    participants: list[RoomParticipant] = []


class RoomState(Room):
    current_track: Optional[dict] = None
    queue: list[dict] = []
    participants: list[RoomParticipant] = []
    server_time: int


class TrackQueueItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    artist: str
    youtube_id: Optional[str] = None
    video_id: Optional[str] = None
    artwork_url: Optional[str] = None
    duration_seconds: int
    vote_count: int
    status: str
    proposed_by_username: Optional[str] = None
    created_at: datetime


class TrackProposalCreate(BaseModel):
    title: str
    artist: str
    youtube_id: str
