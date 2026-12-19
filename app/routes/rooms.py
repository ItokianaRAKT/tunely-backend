import secrets
import string
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.room import Room
from app.models.room_member import RoomMember
from app.models.track import Track
from app.models.user import User
from app.models.vote import Vote
from app.schemas.room import (
    HostTransfer,
    Room as RoomSchema,
    RoomCreate,
    RoomDetail,
    RoomParticipant,
    TrackProposalCreate,
    TrackQueueItem,
)
from app.schemas.vote import VoteResponse
from app.services.player import skip_to_next
from app.services.queue import (
    get_queue,
    get_current_track as find_current_track,
    get_all_room_tracks,
    is_duplicate_in_queue,
)
from app.routes.ws import manager, room_state_payload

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
            participants.insert(0, RoomParticipant(
                username=host.username, role="host", user_id=host.clerk_user_id
            ))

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


def queue_payload(db: Session, room_code: str) -> dict:
    return {
        "tracks": [
            {
                "id": t.id,
                "title": t.title,
                "artist": t.artist,
                "youtube_id": t.youtube_id,
                "video_id": t.video_id,
                "artwork_url": t.artwork_url,
                "duration_seconds": t.duration_seconds,
                "vote_count": t.vote_count,
                "status": t.status,
                "proposed_by_username": t.proposed_by_username,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in get_all_room_tracks(db, room_code)
        ]
    }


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
    db.add(RoomMember(
        room_id=new_room.id, user_id=current_user.clerk_user_id, role="host"
    ))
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
    await manager.broadcast(code, "room_closed", {"code": code})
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
    await manager.broadcast(code, "participant_joined", {
        "username": participant.username,
        "role": participant.role,
        "user_id": participant.user_id,
    })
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
    await manager.broadcast(code, "participant_left", {"username": username})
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

    await manager.broadcast(code, "host_transferred", {
        "username": target_user.username,
        "role": "host",
        "user_id": target_user.clerk_user_id,
    })
    await manager.broadcast(code, "ROOM_STATE", room_state_payload(room, db))
    return target_participant


@router.get("/{code}/tracks", response_model=list[TrackQueueItem])
def get_room_tracks(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    return get_queue(db, code)


@router.post("/{code}/tracks", response_model=TrackQueueItem, status_code=201)
async def propose_track(
    code: str,
    track: TrackProposalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    room = get_room_by_code(code, db)

    if is_duplicate_in_queue(db, room.code, track.youtube_id):
        raise HTTPException(status_code=409, detail="Track already in queue")

    # Resolve video_id from youtube_id if needed
    video_id = track.youtube_id

    proposal = Track(
        room_code=room.code,
        title=track.title,
        artist=track.artist,
        youtube_id=track.youtube_id,
        video_id=video_id,
        proposed_by_user_id=current_user.clerk_user_id,
        status="queued",
        vote_count=0,
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    await manager.broadcast(code, "track_added", {
        "id": proposal.id,
        "title": proposal.title,
        "artist": proposal.artist,
        "youtube_id": proposal.youtube_id,
        "video_id": proposal.video_id,
        "artwork_url": proposal.artwork_url,
        "duration_seconds": proposal.duration_seconds,
        "vote_count": proposal.vote_count,
        "status": proposal.status,
        "proposed_by": current_user.username,
        "created_at": proposal.created_at.isoformat() if proposal.created_at else None,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, room.code))
    return proposal


@router.delete("/{code}/tracks/{track_id}")
async def remove_track(
    code: str,
    track_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)

    proposal = db.scalar(
        select(Track)
        .where(Track.id == track_id)
        .where(Track.room_code == code)
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found")

    # Only proposer or host can remove
    if proposal.proposed_by_user_id != current_user.clerk_user_id:
        room = get_room_by_code(code, db)
        if room.host_id != current_user.clerk_user_id:
            raise HTTPException(status_code=403, detail="Only the proposer or host can remove this track")

    # Cannot remove currently playing track
    if proposal.status == "playing":
        raise HTTPException(status_code=400, detail="Cannot remove the currently playing track")

    db.delete(proposal)
    db.commit()
    await manager.broadcast(code, "track_removed", {"track_id": track_id})
    await manager.broadcast(code, "queue_updated", queue_payload(db, code))
    return {"message": "Track removed", "track_id": track_id}


def get_track_vote(db: Session, user_id: str, track_id: str) -> Vote | None:
    return db.scalar(
        select(Vote)
        .where(Vote.track_id == track_id)
        .where(Vote.user_id == user_id)
    )


async def set_vote(
    db: Session,
    code: str,
    user_id: str,
    username: str,
    track_id: str,
    value: int,
) -> int:
    proposal = db.scalar(
        select(Track)
        .where(Track.id == track_id)
        .where(Track.room_code == code)
        .where(Track.status == "queued")
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found in queue")

    vote = get_track_vote(db, user_id, track_id)
    if vote:
        if vote.value == value:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Already liked this track"
                    if value == 1
                    else "Already disliked this track"
                ),
            )
        proposal.vote_count += 2 * value
        vote.value = value
    else:
        db.add(Vote(user_id=user_id, track_id=track_id, value=value))
        proposal.vote_count += value
    db.commit()

    await manager.broadcast(code, "vote_changed", {
        "track_id": track_id,
        "vote_count": proposal.vote_count,
        "value": value,
        "username": username,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, code))
    return proposal.vote_count


async def clear_vote(
    db: Session,
    code: str,
    user_id: str,
    username: str,
    track_id: str,
    value: int,
) -> int:
    vote = get_track_vote(db, user_id, track_id)
    if not vote or vote.value != value:
        raise HTTPException(
            status_code=404,
            detail="Like not found" if value == 1 else "Dislike not found",
        )

    proposal = db.scalar(select(Track).where(Track.id == track_id))
    if proposal:
        proposal.vote_count -= value
    db.delete(vote)
    db.commit()

    await manager.broadcast(code, "vote_changed", {
        "track_id": track_id,
        "vote_count": proposal.vote_count if proposal else 0,
        "value": value,
        "username": username,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, code))
    return proposal.vote_count if proposal else 0


@router.post("/{code}/tracks/{track_id}/like", response_model=VoteResponse)
async def like_track(
    code: str,
    track_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    vote_count = await set_vote(db, code, current_user.clerk_user_id, current_user.username, track_id, 1)
    return VoteResponse(message="Liked", vote_count=vote_count)


@router.delete("/{code}/tracks/{track_id}/like", response_model=VoteResponse)
async def unlike_track(
    code: str,
    track_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    vote_count = await clear_vote(db, code, current_user.clerk_user_id, current_user.username, track_id, 1)
    return VoteResponse(message="Unliked", vote_count=vote_count)


@router.post("/{code}/tracks/{track_id}/dislike", response_model=VoteResponse)
async def dislike_track(
    code: str,
    track_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    vote_count = await set_vote(db, code, current_user.clerk_user_id, current_user.username, track_id, -1)
    return VoteResponse(message="Disliked", vote_count=vote_count)


@router.delete("/{code}/tracks/{track_id}/dislike", response_model=VoteResponse)
async def undislike_track(
    code: str,
    track_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)
    vote_count = await clear_vote(db, code, current_user.clerk_user_id, current_user.username, track_id, -1)
    return VoteResponse(message="Undisliked", vote_count=vote_count)


@router.get("/{code}/current")
def get_current_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verify_room_access(code, current_user, db)

    track = find_current_track(db, code)
    if not track:
        return {"track": None}

    return {
        "track": {
            "id": track.id,
            "title": track.title,
            "artist": track.artist,
            "youtube_id": track.youtube_id,
            "video_id": track.video_id,
            "artwork_url": track.artwork_url,
            "duration_seconds": track.duration_seconds,
            "vote_count": track.vote_count,
        }
    }


@router.post("/{code}/current/next")
async def skip_to_next_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = verify_host(code, current_user, db)

    next_track = skip_to_next(db, room)

    await manager.broadcast(code, "current_track_changed", {
        "id": next_track.id if next_track else None,
        "title": next_track.title if next_track else None,
        "artist": next_track.artist if next_track else None,
        "youtube_id": next_track.youtube_id if next_track else None,
        "video_id": next_track.video_id if next_track else None,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, code))

    if next_track:
        return {
            "message": "Skipped to next track",
            "track": {
                "id": next_track.id,
                "title": next_track.title,
                "artist": next_track.artist,
                "youtube_id": next_track.youtube_id,
                "video_id": next_track.video_id,
            },
        }
    else:
        return {"message": "No more tracks in queue", "track": None}
