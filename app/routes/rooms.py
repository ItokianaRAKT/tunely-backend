import secrets
import string

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.room import Room
from app.models.participant import Participant
from app.models.track_proposal import TrackProposal
from app.models.user import User
from app.models.vote import Vote
from app.schemas.room import (
    HostTransfer,
    Participant as ParticipantSchema,
    Room as RoomSchema,
    RoomCreate,
    RoomDetail,
)
from app.schemas.track_proposal import TrackProposalCreate, TrackProposal as TrackProposalSchema
from app.schemas.vote import VoteResponse
from app.services.player import skip_to_next
from app.services.playback import (
    as_utc,
    load_duration,
    pause_playback,
    resume_playback,
)
from app.services.queue import get_queue
from app.services.votes import (
    clear_vote as clear_vote_service,
    set_vote as set_vote_service,
)
from app.routes.ws import manager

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


def get_current_participant(code: str, user: User, db: Session) -> Participant:
    room = get_room_by_code(code, db)

    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == user.username)
        .where(Participant.is_active.is_(True))
    )
    if not participant:
        raise HTTPException(status_code=403, detail="You are not in this room")

    return participant


@router.post("/", response_model=RoomSchema, status_code=201)
def create_room(
    room: RoomCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    code = get_unique_code(db)

    new_room = Room(name=room.name, code=code, is_active=True)
    db.add(new_room)
    db.flush()

    host = Participant(username=current_user.username, room_id=new_room.id, role="host")
    db.add(host)
    db.flush()

    new_room.created_by = host.id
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
    get_current_participant(code, current_user, db)
    participants = db.scalars(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.is_active.is_(True))
    ).all()

    return RoomDetail(
        id=room.id,
        name=room.name,
        code=room.code,
        is_active=room.is_active,
        is_paused=room.is_paused,
        created_by=room.created_by,
        participants=participants,
    )


@router.delete("/{code}")
async def delete_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)

    room = get_room_by_code(code, db)

    if room.created_by != participant.id:
        raise HTTPException(status_code=403, detail="Only the host can delete the room")

    room.created_by = None
    db.flush()
    db.delete(room)
    db.commit()
    await manager.broadcast(code, "room_closed", {"code": code})
    return {"message": "Room deleted", "code": code}


def queue_payload(db: Session, room_id: int) -> dict:
    return {
        "tracks": [
            {"id": t.id, "title": t.title, "vote_count": t.vote_count}
            for t in get_queue(db, room_id)
        ]
    }


@router.post("/{code}/join", response_model=ParticipantSchema, status_code=201)
async def join_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    room = get_room_by_code(code, db)

    if not room.is_active:
        raise HTTPException(status_code=400, detail="Room is no longer active")

    existing = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == current_user.username)
    )
    if existing and existing.is_active:
        raise HTTPException(status_code=409, detail="Already in this room")

    if existing:
        existing.is_active = True
        participant = existing
    else:
        participant = Participant(
            username=current_user.username,
            room_id=room.id,
            role="guest",
        )
        db.add(participant)
    db.commit()
    db.refresh(participant)
    await manager.broadcast(code, "participant_joined", {
        "username": participant.username,
        "role": participant.role,
    })
    return participant


@router.post("/{code}/leave")
async def leave_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)

    if participant.role == "host":
        raise HTTPException(
            status_code=400,
            detail="Transfer the host role to another participant before leaving",
        )

    username = participant.username
    participant.is_active = False
    db.commit()

    await manager.broadcast(code, "participant_left", {"username": username})
    return {"message": "Left room", "code": code}


@router.post("/{code}/transfer", response_model=ParticipantSchema)
async def transfer_host(
    code: str,
    payload: HostTransfer,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)
    room = get_room_by_code(code, db)

    if participant.role != "host":
        raise HTTPException(
            status_code=403, detail="Only the host can transfer the host role"
        )

    target = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == payload.username)
        .where(Participant.is_active.is_(True))
    )
    if not target:
        raise HTTPException(status_code=404, detail="Participant not found")
    if target.id == participant.id:
        raise HTTPException(status_code=400, detail="You are already the host")

    participant.role = "guest"
    target.role = "host"
    room.created_by = target.id
    db.commit()
    db.refresh(target)

    await manager.broadcast(code, "host_transferred", {
        "username": target.username,
        "role": target.role,
    })
    return target


@router.get("/{code}/tracks", response_model=list[TrackProposalSchema])
def get_room_tracks(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    get_current_participant(code, current_user, db)

    room = get_room_by_code(code, db)
    tracks = get_queue(db, room.id)
    return tracks


@router.post("/{code}/tracks", response_model=TrackProposalSchema, status_code=201)
async def propose_track(
    code: str,
    track: TrackProposalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)

    room = get_room_by_code(code, db)

    duplicate = db.scalar(
        select(TrackProposal)
        .where(TrackProposal.room_id == room.id)
        .where(TrackProposal.youtube_id == track.youtube_id)
        .where(TrackProposal.status == "queued")
    )
    if duplicate:
        raise HTTPException(status_code=409, detail="Track already in queue")

    proposal = TrackProposal(
        room_id=room.id,
        proposed_by=participant.id,
        title=track.title,
        artist=track.artist,
        youtube_id=track.youtube_id,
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
        "vote_count": proposal.vote_count,
        "proposed_by": current_user.username,
    })
    return proposal


@router.delete("/{code}/tracks/{track_id}")
async def remove_track(
    code: str,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)

    proposal = db.scalar(
        select(TrackProposal)
        .where(TrackProposal.id == track_id)
        .where(TrackProposal.room_id == participant.room_id)
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found")

    if proposal.proposed_by != participant.id:
        raise HTTPException(status_code=403, detail="Only the proposer can remove this track")

    room = get_room_by_code(code, db)
    if room.current_track_id == proposal.id or proposal.status == "playing":
        raise HTTPException(
            status_code=400, detail="Cannot remove a track that is currently playing"
        )

    has_like = db.scalar(
        select(Vote)
        .where(Vote.proposal_id == proposal.id)
        .where(Vote.value == 1)
    )
    if has_like:
        raise HTTPException(
            status_code=400, detail="Cannot remove a track that has been liked"
        )

    db.delete(proposal)
    db.commit()
    await manager.broadcast(code, "track_removed", {"track_id": track_id})
    return {"message": "Track removed", "track_id": track_id}


async def set_vote(
    db: Session,
    code: str,
    participant: Participant,
    username: str,
    track_id: int,
    value: int,
) -> int:
    proposal = set_vote_service(db, participant, track_id, value)

    await manager.broadcast(code, "vote_changed", {
        "track_id": track_id,
        "vote_count": proposal.vote_count,
        "value": value,
        "username": username,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, proposal.room_id))
    return proposal.vote_count


async def clear_vote(
    db: Session,
    code: str,
    participant: Participant,
    username: str,
    track_id: int,
    value: int,
) -> int:
    proposal = clear_vote_service(db, participant, track_id, value)

    await manager.broadcast(code, "vote_changed", {
        "track_id": track_id,
        "vote_count": proposal.vote_count,
        "value": value,
        "username": username,
    })
    await manager.broadcast(code, "queue_updated", queue_payload(db, proposal.room_id))
    return proposal.vote_count


@router.post("/{code}/tracks/{track_id}/like", response_model=VoteResponse)
async def like_track(
    code: str,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)
    vote_count = await set_vote(db, code, participant, current_user.username, track_id, 1)
    return VoteResponse(message="Liked", vote_count=vote_count)


@router.delete("/{code}/tracks/{track_id}/like", response_model=VoteResponse)
async def unlike_track(
    code: str,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)
    vote_count = await clear_vote(db, code, participant, current_user.username, track_id, 1)
    return VoteResponse(message="Unliked", vote_count=vote_count)


@router.post("/{code}/tracks/{track_id}/dislike", response_model=VoteResponse)
async def dislike_track(
    code: str,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)
    vote_count = await set_vote(db, code, participant, current_user.username, track_id, -1)
    return VoteResponse(message="Disliked", vote_count=vote_count)


@router.delete("/{code}/tracks/{track_id}/dislike", response_model=VoteResponse)
async def undislike_track(
    code: str,
    track_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)
    vote_count = await clear_vote(db, code, participant, current_user.username, track_id, -1)
    return VoteResponse(message="Undisliked", vote_count=vote_count)


@router.get("/{code}/current")
def get_current_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    get_current_participant(code, current_user, db)

    room = get_room_by_code(code, db)
    if not room or not room.current_track_id:
        return {
            "track": None,
            "is_paused": room.is_paused if room else False,
            "started_at": None,
        }

    track = db.scalar(
        select(TrackProposal).where(TrackProposal.id == room.current_track_id)
    )
    if not track:
        return {
            "track": None,
            "is_paused": room.is_paused,
            "started_at": None,
        }

    return {
        "track": {
            "id": track.id,
            "title": track.title,
            "artist": track.artist,
            "youtube_id": track.youtube_id,
            "vote_count": track.vote_count,
            "duration_seconds": track.duration_seconds,
        },
        "is_paused": room.is_paused,
        "started_at": as_utc(room.playback_started_at).isoformat()
        if room.playback_started_at
        else None,
    }


@router.post("/{code}/current/next")
async def skip_to_next_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    participant = get_current_participant(code, current_user, db)

    if participant.role != "host":
        raise HTTPException(status_code=403, detail="Only the host can skip tracks")

    room = get_room_by_code(code, db)

    next_track = skip_to_next(db, room)

    duration = None
    if next_track:
        duration = await load_duration(db, next_track)

    await manager.broadcast(code, "current_track_changed", {
        "id": room.current_track_id,
        "title": next_track.title if next_track else None,
        "artist": next_track.artist if next_track else None,
        "youtube_id": next_track.youtube_id if next_track else None,
        "duration_seconds": duration,
        "started_at": room.playback_started_at.isoformat()
        if room.playback_started_at
        else None,
    })

    if next_track:
        return {
            "message": "Skipped to next track",
            "track": {
                "id": next_track.id,
                "title": next_track.title,
                "artist": next_track.artist,
                "youtube_id": next_track.youtube_id,
                "duration_seconds": duration,
            },
        }
    else:
        return {"message": "No more tracks in queue", "track": None}


@router.post("/{code}/current/pause")
async def pause_current_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Freeze the playback clock. Host only, like the lock trigger itself."""
    participant = get_current_participant(code, current_user, db)

    if participant.role != "host":
        raise HTTPException(status_code=403, detail="Only the host can pause playback")

    room = get_room_by_code(code, db)

    if room.playback_started_at is None:
        raise HTTPException(status_code=409, detail="Nothing is playing")
    if not pause_playback(db, room):
        raise HTTPException(status_code=409, detail="Playback is already paused")

    payload = {
        "is_paused": True,
        "paused_at": as_utc(room.paused_at).isoformat(),
        "started_at": as_utc(room.playback_started_at).isoformat(),
    }
    await manager.broadcast(code, "playback_paused", payload)
    return {"message": "Playback paused", **payload}


@router.post("/{code}/current/resume")
async def resume_current_track(
    code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Unfreeze the clock, shifting it forward by the paused duration.

    The shift keeps the remaining playback time intact, so the T-20s lock
    still fires at the right moment after a pause.
    """
    participant = get_current_participant(code, current_user, db)

    if participant.role != "host":
        raise HTTPException(
            status_code=403, detail="Only the host can resume playback"
        )

    room = get_room_by_code(code, db)

    if not room.is_paused:
        raise HTTPException(status_code=409, detail="Playback is not paused")
    if not resume_playback(db, room):
        raise HTTPException(status_code=409, detail="Playback is not paused")

    payload = {
        "is_paused": False,
        "started_at": as_utc(room.playback_started_at).isoformat()
        if room.playback_started_at
        else None,
    }
    await manager.broadcast(code, "playback_resumed", payload)
    return {"message": "Playback resumed", **payload}
