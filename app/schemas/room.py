from pydantic import BaseModel, ConfigDict


class RoomParticipant(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    username: str
    role: str
    user_id: str | None = None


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
    host_id: str | None = None
    player_user_id: str | None = None
    mode: str
    is_playing: bool
    start_at: int | None = None
    paused_at_position: float


class RoomDetail(Room):
    participants: list[RoomParticipant] = []
