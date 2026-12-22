import secrets
import string

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.room import Room
from app.models.room_member import RoomMember
from app.models.track import Track
from app.models.user import User
from app.routes.ws import broadcast_event, room_state_payload
from app.schemas.room import (
    HostTransfer,
    RoomCreate,
    RoomDetail,
    RoomParticipant,
)
from app.schemas.room import (
    Room as RoomSchema,
)

router = APIRouter(
    prefix="/rooms",
    tags=["rooms"],
)


def generate_code(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def get_unique_code(db: Session) -> str:
    for _ in range(20):
        code = generate_code()
        exists = db.scalar(select(Room).where(Room.code == code))
        if not exists:
            return code
    raise HTTPException(status_code=500, detail="Could not generate unique code")


def get_room_by_code(code: str, db: Session) -> Room:
    room = db.scalar(select(Room).where(Room.code == code))
    if not room:
        raise HTTPException(status_code=404, detail="Room not found")
    return room


def get_room_participants(code: str, db: Session) -> list[RoomParticipant]:
    """Get room participants from persisted membership, host included."""
    room = get_room_by_code(code, db)
    members = db.scalars(
        select(RoomMember)
        .join(User, User.clerk_user_id == RoomMember.user_id)
        .where(RoomMember.room_id == room.id)
    ).all()

    participants = [
        RoomParticipant(
            username=member.user.username,
            role="host" if member.user_id == room.host_id else member.role,
            user_id=member.user_id,
        )
        for member in members
    ]

    # The host is always a participant, even on rooms predating room_members.
    if room.host_id and not any(p.user_id == room.host_id for p in participants):
        host = db.scalar(select(User).where(User.clerk_user_id == room.host_id))
        if host:
            participants.insert(
                0, RoomParticipant(username=host.username, role="host", user_id=host.clerk_user_id)
            )

    return participants


def verify_room_access(code: str, user: User, db: Session) -> Room:
    """Verify the user is host, a persisted member, or a track proposer."""
    room = get_room_by_code(code, db)

    if room.host_id == user.clerk_user_id:
        return room

    member = db.scalar(
        select(RoomMember)
        .where(RoomMember.room_id == room.id)
        .where(RoomMember.user_id == user.clerk_user_id)
    )
    if member:
        return room

    # Rooms created before room_members existed still expose track proposers.
    has_track = db.scalar(
        select(Track)
        .where(Track.room_code == code)
        .where(Track.proposed_by_user_id == user.clerk_user_id)
    )
    if has_track:
        return room

    raise HTTPException(status_code=403, detail="You are not in this room")


def verify_host(code: str, user: User, db: Session) -> Room:
    """Verify user is the host of the room."""
    room = get_room_by_code(code, db)
    if room.host_id != user.clerk_user_id:
        raise HTTPException(status_code=403, detail="Only the host can perform this action")
    return room


@router.post("/", response_model=RoomSchema, status_code=201)
def create_room(
    room: RoomCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    code = get_unique_code(db)

    new_room = Room(name=room.name, code=code, is_active=True, host_id=current_user.clerk_user_id)
    db.add(new_room)
    db.flush()
    db.add(RoomMember(room_id=new_room.id, user_id=current_user.clerk_user_id, role="host"))
    db.commit()
    db.refresh(new_room)
    return new_room


@router.get("/{code}", response_model=RoomDetail)
def get_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = get_room_by_code(code, db)
    verify_room_access(code, current_user, db)
    participants = get_room_participants(code, db)

    return RoomDetail(
        id=room.id,
        name=room.name,
        code=room.code,
        is_active=room.is_active,
        host_id=room.host_id,
        player_user_id=room.player_user_id,
        mode=room.mode,
        is_playing=room.is_playing,
        start_at=room.start_at,
        paused_at_position=room.paused_at_position,
        participants=participants,
    )


@router.delete("/{code}")
async def delete_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = verify_host(code, current_user, db)

    db.delete(room)
    db.commit()
    await broadcast_event(code, "room_closed", {"code": code})
    return {"message": "Room deleted", "code": code}


@router.post("/{code}/join", response_model=RoomParticipant, status_code=201)
async def join_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = get_room_by_code(code, db)

    if not room.is_active:
        raise HTTPException(status_code=400, detail="Room is no longer active")

    role = "host" if room.host_id == current_user.clerk_user_id else "guest"
    member = db.scalar(
        select(RoomMember)
        .where(RoomMember.room_id == room.id)
        .where(RoomMember.user_id == current_user.clerk_user_id)
    )
    if member is None:
        db.add(RoomMember(room_id=room.id, user_id=current_user.clerk_user_id, role=role))
        db.commit()

    participant = RoomParticipant(
        username=current_user.username,
        role=role,
        user_id=current_user.clerk_user_id,
    )
    await broadcast_event(
        code,
        "participant_joined",
        {
            "username": participant.username,
            "role": participant.role,
            "userId": participant.user_id,
        },
    )
    return participant


@router.post("/{code}/leave")
async def leave_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = get_room_by_code(code, db)

    if room.host_id == current_user.clerk_user_id:
        raise HTTPException(
            status_code=400,
            detail="Transfer the host role to another participant before leaving",
        )

    member = db.scalar(
        select(RoomMember)
        .where(RoomMember.room_id == room.id)
        .where(RoomMember.user_id == current_user.clerk_user_id)
    )
    if member:
        db.delete(member)
        db.commit()

    username = current_user.username
    await broadcast_event(code, "participant_left", {"username": username})
    return {"message": "Left room", "code": code}


@router.post("/{code}/transfer", response_model=RoomParticipant)
async def transfer_host(
    code: str,
    payload: HostTransfer,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = verify_host(code, current_user, db)

    target_user = db.scalar(select(User).where(User.username == payload.username))
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    member = db.scalar(
        select(RoomMember)
        .where(RoomMember.room_id == room.id)
        .where(RoomMember.user_id == target_user.clerk_user_id)
    )
    if not member and room.host_id != target_user.clerk_user_id:
        has_track = db.scalar(
            select(Track)
            .where(Track.room_code == code)
            .where(Track.proposed_by_user_id == target_user.clerk_user_id)
        )
        if not has_track:
            raise HTTPException(status_code=404, detail="Participant not found in this room")

    if target_user.clerk_user_id == current_user.clerk_user_id:
        raise HTTPException(status_code=400, detail="You are already the host")

    room.host_id = target_user.clerk_user_id
    if member:
        member.role = "host"
    old_host = db.scalar(
        select(RoomMember)
        .where(RoomMember.room_id == room.id)
        .where(RoomMember.user_id == current_user.clerk_user_id)
    )
    if old_host:
        old_host.role = "guest"
    db.commit()

    target_participant = RoomParticipant(
        username=target_user.username,
        role="host",
        user_id=target_user.clerk_user_id,
    )

    await broadcast_event(
        code,
        "host_transferred",
        {
            "username": target_user.username,
            "role": "host",
            "userId": target_user.clerk_user_id,
        },
    )
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))
    return target_participant
