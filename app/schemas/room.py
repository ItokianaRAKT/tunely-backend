from pydantic import BaseModel, ConfigDict


class Participant(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: str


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
    created_by: int | None = None


class RoomDetail(Room):
    participants: list[Participant] = []