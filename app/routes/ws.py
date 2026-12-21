import json
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, Query
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import SECRET_KEY, ALGORITHM
from app.database import SessionLocal
from app.models.room import Room
from app.models.participant import Participant
from app.models.track_proposal import TrackProposal
from app.models.user import User
from app.services.player import skip_to_next
from app.services.playback import as_utc, load_duration, pause_playback, resume_playback
from app.services.queue import get_queue, is_duplicate_proposal
from app.services.votes import clear_vote as clear_vote_service
from app.services.votes import set_vote as set_vote_service


router = APIRouter()


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, dict[str, WebSocket]] = {}

    async def connect(self, websocket: WebSocket, code: str, username: str):
        await websocket.accept()
        if code not in self.active_connections:
            self.active_connections[code] = {}
        self.active_connections[code][username] = websocket

    def disconnect(self, code: str, username: str, websocket: WebSocket | None = None):
        """Drop the socket for ``username``.

        When ``websocket`` is given, the entry is only removed if it still
        points at that socket: a newer connection for the same user must not
        be unregistered by the older one closing.
        """
        room = self.active_connections.get(code)
        if not room:
            return
        if websocket is not None and room.get(username) is not websocket:
            return
        room.pop(username, None)
        if not room:
            del self.active_connections[code]

    async def broadcast(self, code: str, event: str, data: Any):
        room = self.active_connections.get(code)
        if not room:
            return
        message = json.dumps({"event": event, "data": data})
        dead: list[str] = []
        for username, ws in room.items():
            try:
                await ws.send_text(message)
            except Exception:
                # The socket is gone: forget it instead of failing every
                # future broadcast for this room.
                dead.append(username)
        for username in dead:
            self.disconnect(code, username, websocket=room[username])


manager = ConnectionManager()


def get_user_from_token(token: str, db: Session) -> User | None:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = int(payload.get("sub"))
    except (JWTError, ValueError, TypeError):
        return None
    user = db.scalar(select(User).where(User.id == user_id))
    if not user or not user.is_active:
        return None
    return user


@router.websocket("/rooms/{code}/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    code: str,
    token: str = Query(...),
):
    db = SessionLocal()
    username: str | None = None
    try:
        user = get_user_from_token(token, db)
        if not user:
            await websocket.close(code=4001, reason="Invalid token")
            return

        room = db.scalar(select(Room).where(Room.code == code))
        if not room:
            await websocket.close(code=4004, reason="Room not found")
            return

        participant = db.scalar(
            select(Participant)
            .where(Participant.room_id == room.id)
            .where(Participant.username == user.username)
            .where(Participant.is_active.is_(True))
        )
        if not participant:
            await websocket.close(code=4003, reason="You are not in this room")
            return

        username = user.username
        await manager.connect(websocket, code, username)
        await manager.broadcast(code, "participant_joined", {
            "username": username,
            "role": participant.role,
        })

        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            event = msg.get("event")
            data = msg.get("data", {})

            # REST handlers commit on their own sessions: drop this session's
            # cached rows so every event reads the current playback and role
            # state instead of the values captured at connect time.
            db.expire_all()

            if event == "like":
                await handle_like(code, username, data, db)
            elif event == "unlike":
                await handle_unlike(code, username, data, db)
            elif event == "dislike":
                await handle_dislike(code, username, data, db)
            elif event == "undislike":
                await handle_undislike(code, username, data, db)
            elif event == "propose_track":
                await handle_propose(code, username, data, db)
            elif event == "skip":
                await handle_skip(code, username, db)
            elif event == "pause":
                await handle_pause(code, username, db)
            elif event == "resume":
                await handle_resume(code, username, db)

    except WebSocketDisconnect:
        # The socket is gone but the participant is still a member of the
        # room: only an explicit leave (REST) announces participant_left.
        if username is not None:
            manager.disconnect(code, username, websocket=websocket)
    finally:
        db.close()


async def broadcast_vote(
    db: Session,
    code: str,
    room_id: int,
    proposal: TrackProposal,
    username: str,
    value: int,
):
    queue = get_queue(db, room_id)

    await manager.broadcast(code, "vote_changed", {
        "track_id": proposal.id,
        "vote_count": proposal.vote_count,
        "value": value,
        "username": username,
    })
    await manager.broadcast(code, "queue_updated", {
        "tracks": [{"id": t.id, "title": t.title, "vote_count": t.vote_count} for t in queue]
    })


async def handle_vote(
    code: str,
    username: str,
    data: dict,
    db: Session,
    value: int,
):
    track_id = data.get("track_id")
    if not track_id:
        return

    participant = get_active_participant(db, code, username)
    if not participant:
        return

    try:
        proposal = set_vote_service(db, participant, track_id, value)
    except HTTPException:
        return

    await broadcast_vote(db, code, participant.room_id, proposal, username, value)


async def handle_clear_vote(
    code: str,
    username: str,
    data: dict,
    db: Session,
    value: int,
):
    track_id = data.get("track_id")
    if not track_id:
        return

    participant = get_active_participant(db, code, username)
    if not participant:
        return

    try:
        proposal = clear_vote_service(db, participant, track_id, value)
    except HTTPException:
        return

    await broadcast_vote(db, code, participant.room_id, proposal, username, value)


def get_active_participant(db: Session, code: str, username: str) -> Participant | None:
    room = db.scalar(select(Room).where(Room.code == code))
    if not room:
        return None
    return db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
        .where(Participant.is_active.is_(True))
    )


async def handle_like(code: str, username: str, data: dict, db: Session):
    await handle_vote(code, username, data, db, 1)


async def handle_unlike(code: str, username: str, data: dict, db: Session):
    await handle_clear_vote(code, username, data, db, 1)


async def handle_dislike(code: str, username: str, data: dict, db: Session):
    await handle_vote(code, username, data, db, -1)


async def handle_undislike(code: str, username: str, data: dict, db: Session):
    await handle_clear_vote(code, username, data, db, -1)


async def handle_propose(code: str, username: str, data: dict, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
        .where(Participant.is_active.is_(True))
    )
    if not participant:
        return

    title = (data.get("title") or "").strip()
    artist = (data.get("artist") or "").strip()
    youtube_id = data.get("youtube_id") or ""
    raw_duration = data.get("duration_seconds")
    duration = (
        raw_duration
        if isinstance(raw_duration, int) and not isinstance(raw_duration, bool)
        else None
    )

    if not title:
        return

    if is_duplicate_proposal(db, room.id, title, artist):
        return

    proposal = TrackProposal(
        room_id=room.id,
        proposed_by=participant.id,
        title=title,
        artist=artist,
        youtube_id=youtube_id,
        duration_seconds=duration,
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
        "proposed_by": participant.username,
    })


async def handle_skip(code: str, username: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
        .where(Participant.is_active.is_(True))
    )
    if not participant or participant.role != "host":
        return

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


async def handle_pause(code: str, username: str, db: Session):
    """Freeze the playback clock. Host only, like the lock trigger."""
    room = db.scalar(select(Room).where(Room.code == code))
    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
        .where(Participant.is_active.is_(True))
    )
    if not participant or participant.role != "host":
        return
    if room.playback_started_at is None or not pause_playback(db, room):
        return

    await manager.broadcast(code, "playback_paused", {
        "is_paused": True,
        "paused_at": as_utc(room.paused_at).isoformat(),
        "started_at": as_utc(room.playback_started_at).isoformat(),
    })


async def handle_resume(code: str, username: str, db: Session):
    """Unfreeze the clock, shifting it forward by the paused duration."""
    room = db.scalar(select(Room).where(Room.code == code))
    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
        .where(Participant.is_active.is_(True))
    )
    if not participant or participant.role != "host":
        return
    if not resume_playback(db, room):
        return

    await manager.broadcast(code, "playback_resumed", {
        "is_paused": False,
        "started_at": as_utc(room.playback_started_at).isoformat()
        if room.playback_started_at
        else None,
    })
