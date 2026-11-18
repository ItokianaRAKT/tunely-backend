import asyncio
import json
import math
import time
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.deps import resolve_user_from_token
from app.models.participant import Participant
from app.models.room import Room
from app.models.track import Track
from app.models.user import User
from app.models.vote import Vote
from app.services.innertube import resolve_track_metadata

router = APIRouter()


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, dict[str, WebSocket]] = {}

    async def connect(self, websocket: WebSocket, code: str, user_id: str):
        await websocket.accept()
        self.active_connections.setdefault(code, {})[user_id] = websocket

    def disconnect(self, code: str, user_id: str):
        if code not in self.active_connections:
            return
        self.active_connections[code].pop(user_id, None)
        if not self.active_connections[code]:
            del self.active_connections[code]

    async def broadcast(self, code: str, event: str, data: Any):
        if code not in self.active_connections:
            return
        payload = {"event": event, "data": {**(data or {}), "serverTime": int(time.time() * 1000)}}
        for ws in list(self.active_connections.get(code, {}).values()):
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                pass

    async def close_for_user(
        self, code: str, user_id: str, close_code: int = 4403, reason: str = ""
    ) -> None:
        """Close a single participant's socket (4403 = kicked by the host)."""
        ws = self.active_connections.get(code, {}).get(user_id)
        if ws is None:
            return
        try:
            await ws.close(code=close_code, reason=reason)
        except Exception:
            pass


manager = ConnectionManager()


def now_ms() -> int:
    return int(time.time() * 1000)


def serialize_track(track: Track, db: Session) -> dict[str, Any]:
    score = db.scalar(
        select(func.coalesce(func.sum(Vote.value), 0)).where(Vote.track_id == track.id)
    ) or 0
    return {
        "id": track.id,
        "title": track.title,
        "artist": track.artist,
        "videoId": track.video_id,
        "artworkUrl": track.artwork_url,
        "durationSeconds": track.duration_seconds,
        "score": int(score),
    }


def get_current_track_payload(room: Room, db: Session):
    # The live queue marks its current song through tracks.status; the
    # room.current_track_id column belongs to the legacy REST flow.
    track = db.scalar(
        select(Track).where(Track.room_code == room.code, Track.status == "playing")
    )
    if track is None:
        return None
    return serialize_track(track, db)


def room_state_payload(room: Room, db: Session) -> dict[str, Any]:
    queue = [
        serialize_track(track, db)
        for track in db.scalars(
            select(Track)
            .where(Track.room_code == room.code)
            .order_by(Track.created_at.asc())
        ).all()
    ]
    participants = db.scalars(select(Participant).where(Participant.room_id == room.id)).all()
    # Resolve each participant's account id so clients can recognise
    # themselves (and the host) in the list.
    user_ids = {
        row.username: row.clerk_user_id
        for row in db.scalars(
            select(User).where(User.username.in_([p.username for p in participants]))
        ).all()
    }
    return {
        "serverTime": now_ms(),
        "code": room.code,
        "id": room.id,
        "hostId": room.host_id,
        "playerUserId": room.player_user_id,
        "mode": room.mode,
        "isPlaying": room.is_playing,
        "startAt": room.start_at,
        "pausedAtPosition": room.paused_at_position,
        "currentTrack": get_current_track_payload(room, db),
        "queue": queue,
        "participants": [
            {
                "id": p.id,
                "username": p.username,
                "role": p.role,
                "userId": user_ids.get(p.username),
            }
            for p in participants
        ],
    }


def get_user_from_token(token: str, db: Session) -> User | None:
    # Same acceptance rules as the HTTP bearer dependency: a verified Clerk
    # JWT or the legacy opaque token from /auth/login.
    return resolve_user_from_token(token, db)


async def broadcast_event(code: str, event: str, data: dict[str, Any] | None = None):
    payload = {"event": event, "data": {**(data or {}), "serverTime": now_ms()}}
    if code not in manager.active_connections:
        return
    for ws in list(manager.active_connections.get(code, {}).values()):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            pass


def notify_room_event(code: str, event: str, data: dict[str, Any] | None = None):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(broadcast_event(code, event, data))
    else:
        loop.create_task(broadcast_event(code, event, data))


async def handle_host_play(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    # Remember which queued song is now playing so the queue can mark it
    # and protect it from removal.
    track = None
    track_id = data.get("trackId")
    if track_id:
        track = db.scalar(
            select(Track).where(Track.id == str(track_id), Track.room_code == code)
        )
    if track is None and data.get("videoId"):
        track = db.scalar(
            select(Track)
            .where(Track.room_code == code, Track.video_id == str(data.get("videoId")))
        )
    if track is not None:
        for other in db.scalars(
            select(Track).where(Track.room_code == code, Track.status == "playing")
        ).all():
            if other.id != track.id:
                other.status = "queued"
        track.status = "playing"
    room.is_playing = True
    room.start_at = now_ms()
    room.paused_at_position = float(data.get("pausedAtPosition", room.paused_at_position) or 0)
    db.commit()
    await broadcast_event(code, "SYNC_PLAY", {
        "videoId": data.get("videoId") or (track.video_id if track else None) or "",
        "startAt": room.start_at,
        "pausedAtPosition": room.paused_at_position,
    })
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_pause(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    room.is_playing = False
    room.paused_at_position = float(data.get("pausedAtPosition", room.paused_at_position) or 0)
    db.commit()
    await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": room.paused_at_position})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_seek(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    try:
        position = float(data.get("position", 0) or 0)
    except (TypeError, ValueError):
        return
    if position < 0:
        return
    if room.is_playing and room.start_at:
        # Rewind the start timestamp so every client recomputes the
        # playback position from (now - start_at).
        room.start_at = now_ms() - int(position * 1000)
        db.commit()
        current = get_current_track_payload(room, db)
        await broadcast_event(code, "SYNC_PLAY", {
            "videoId": (current or {}).get("videoId") or "",
            "startAt": room.start_at,
            "pausedAtPosition": 0.0,
        })
    else:
        room.paused_at_position = position
        db.commit()
        await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": position})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_add_track(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None:
        return
    title = str(data.get("title") or "").strip()
    artist = str(data.get("artist") or "Unknown artist").strip()
    video_id = data.get("videoId") or data.get("youtubeId")
    if not title:
        return
    if not video_id:
        resolved = resolve_track_metadata(title, artist)
        if resolved is None:
            return
        video_id = resolved["video_id"]
        title = resolved["title"]
        artist = resolved["artist"]
    track = Track(
        id=f"{int(time.time() * 1000)}-{len(db.scalars(select(Track).where(Track.room_code == room.code)).all())}",
        room_code=room.code,
        title=title,
        artist=artist,
        artwork_url=data.get("artworkUrl") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        duration_seconds=int(data.get("durationSeconds") or 0),
        video_id=str(video_id),
        added_by_user_id=user_id,
        status="queued",
    )
    db.add(track)
    db.commit()
    await broadcast_event(code, "QUEUE_SYNC", {"queue": [serialize_track(t, db) for t in db.scalars(select(Track).where(Track.room_code == room.code)).all()]})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_remove_track(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    track_id = str(data.get("trackId") or "")
    if not track_id:
        return
    track = db.scalar(select(Track).where(Track.id == track_id, Track.room_code == code))
    if track is None:
        return
    # The song currently playing is off limits, whatever its votes.
    if track.status == "playing":
        return
    db.delete(track)
    db.commit()
    queue = [
        serialize_track(t, db)
        for t in db.scalars(
            select(Track).where(Track.room_code == code).order_by(Track.created_at.asc())
        ).all()
    ]
    await broadcast_event(code, "QUEUE_SYNC", {"queue": queue})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_skip(code: str, user_id: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    queue = db.scalars(
        select(Track).where(Track.room_code == code).order_by(Track.created_at.asc())
    ).all()
    playing_index = next((i for i, t in enumerate(queue) if t.status == "playing"), None)
    next_track = None
    if playing_index is not None and playing_index + 1 < len(queue):
        next_track = queue[playing_index + 1]
    elif playing_index is None and queue:
        # Nothing playing yet: start from the head of the queue.
        next_track = queue[0]
    for queued in queue:
        if queued.status == "playing":
            queued.status = "queued"
    if next_track is None:
        # End of the queue: stop the room on an empty current track.
        room.is_playing = False
        room.paused_at_position = 0.0
        db.commit()
        await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": 0.0})
    else:
        next_track.status = "playing"
        room.is_playing = True
        room.start_at = now_ms()
        room.paused_at_position = 0.0
        db.commit()
        await broadcast_event(code, "SYNC_PLAY", {
            "videoId": next_track.video_id or "",
            "startAt": room.start_at,
            "pausedAtPosition": 0.0,
        })
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_toggle_vote(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None:
        return
    track_id = data.get("trackId") or data.get("track_id")
    value = int(data.get("value", 0))
    if not track_id or value not in {1, -1}:
        return
    track = db.scalar(select(Track).where(Track.id == str(track_id), Track.room_code == room.code))
    if track is None:
        return
    existing = db.scalar(
        select(Vote).where(Vote.track_id == str(track_id), Vote.user_id == user_id)
    )
    if existing:
        if existing.value == value:
            db.delete(existing)
        else:
            existing.value = value
    else:
        db.add(Vote(user_id=user_id, track_id=str(track_id), value=value))
    db.commit()
    await broadcast_event(code, "QUEUE_SYNC", {"queue": [serialize_track(t, db) for t in db.scalars(select(Track).where(Track.room_code == room.code)).all()]})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_vote_skip(code: str, user_id: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None:
        return
    participants = db.scalars(select(Participant).where(Participant.room_id == room.id)).all()
    required = max(1, math.ceil(len(participants) * 0.5))
    queue = db.scalars(select(Track).where(Track.room_code == room.code).order_by(Track.created_at.asc())).all()
    votes_key = "skip_votes" if room.code not in {} else room.code
    skip_votes = getattr(handle_vote_skip, "cache", {})
    handle_vote_skip.cache = skip_votes
    room_key = str(room.id)
    skip_votes.setdefault(room_key, set())
    playing_index = next((i for i, t in enumerate(queue) if t.status == "playing"), None)
    if playing_index is not None and playing_index + 1 < len(queue):
        next_track = queue[playing_index + 1]
    elif playing_index is None and queue:
        next_track = queue[0]
    else:
        next_track = None
    if next_track is not None:
        skip_votes[room_key].add(user_id)
        if len(skip_votes[room_key]) >= required:
            skip_votes[room_key].clear()
            for queued in queue:
                if queued.status == "playing":
                    queued.status = "queued"
            next_track.status = "playing"
            room.is_playing = True
            room.start_at = now_ms()
            db.commit()
            await broadcast_event(code, "SYNC_PLAY", {
                "videoId": next_track.video_id or "",
                "startAt": room.start_at,
            })
    await broadcast_event(code, "SKIP_VOTES_UPDATE", {"count": len(skip_votes.get(room_key, set())), "required": required})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_update_room_settings(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    if "mode" in data and data["mode"] in {"PARTY", "REMOTE"}:
        room.mode = str(data["mode"])
    if "playerUserId" in data:
        room.player_user_id = data["playerUserId"]
    db.commit()
    await broadcast_event(code, "ROOM_SETTINGS_UPDATED", {"mode": room.mode, "playerUserId": room.player_user_id})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_kick_participant(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    username = str(data.get("username") or "")
    if not username:
        return
    participant = db.scalar(
        select(Participant)
        .where(Participant.room_id == room.id)
        .where(Participant.username == username)
    )
    # The host — including the caller — can never be kicked.
    if participant is None or participant.role == "host":
        return
    target = db.scalar(select(User).where(User.username == username))
    db.delete(participant)
    db.commit()
    await broadcast_event(code, "participant_kicked", {"username": username})
    if target is not None:
        await manager.close_for_user(code, target.clerk_user_id)
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


@router.websocket("/rooms/{code}/ws")
async def websocket_endpoint(websocket: WebSocket, code: str, token: str = Query(...)):
    db = SessionLocal()
    username = None
    user_id = None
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
        )
        if not participant:
            await websocket.close(code=4003, reason="You are not in this room")
            return

        username = user.username
        user_id = user.clerk_user_id
        await manager.connect(websocket, code, user_id)
        await broadcast_event(code, "participant_joined", {"username": username, "role": participant.role})
        await websocket.send_text(json.dumps({"event": "ROOM_STATE", "data": room_state_payload(room, db)}))

        while True:
            raw = await websocket.receive_text()
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            event = str(message.get("event") or "").upper()
            payload = message.get("data") or {}

            if event == "HOST_PLAY":
                await handle_host_play(code, user_id, payload, db)
            elif event == "HOST_PAUSE":
                await handle_host_pause(code, user_id, payload, db)
            elif event == "HOST_SEEK":
                await handle_host_seek(code, user_id, payload, db)
            elif event in {"ADD_TRACK", "PROPOSE_TRACK"}:
                await handle_add_track(code, user_id, payload, db)
            elif event == "REMOVE_TRACK":
                await handle_remove_track(code, user_id, payload, db)
            elif event in {"TOGGLE_VOTE", "LIKE"}:
                await handle_toggle_vote(code, user_id, {**payload, "value": 1}, db)
            elif event in {"UNLIKE", "DISLIKE"}:
                await handle_toggle_vote(code, user_id, {**payload, "value": -1}, db)
            elif event == "VOTE_SKIP":
                await handle_vote_skip(code, user_id, db)
            elif event == "HOST_SKIP":
                await handle_host_skip(code, user_id, db)
            elif event == "UPDATE_ROOM_SETTINGS":
                await handle_update_room_settings(code, user_id, payload, db)
            elif event == "KICK_PARTICIPANT":
                await handle_kick_participant(code, user_id, payload, db)
            elif event == "SKIP":
                await handle_vote_skip(code, user_id, db)
    except WebSocketDisconnect:
        if user_id:
            manager.disconnect(code, user_id)
            await broadcast_event(code, "participant_left", {"username": username})
    finally:
        db.close()
