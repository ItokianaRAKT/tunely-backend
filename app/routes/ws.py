import asyncio
import json
import logging
import math
import time
from typing import Any
from collections import defaultdict

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.deps import resolve_user_from_token
from app.models.room import Room
from app.models.room_member import RoomMember
from app.models.track import Track
from app.models.user import User
from app.models.vote import Vote
from app.services.innertube import resolve_track_metadata
from app.services.queue import get_all_room_tracks

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 16 * 1024


def as_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, dict[str, WebSocket]] = {}
        # Track participant info per room: user_id -> {username, role}
        self.participants: dict[str, dict[str, dict]] = defaultdict(dict)

    def connect(self, websocket: WebSocket, code: str, user_id: str, username: str, role: str):
        self.active_connections.setdefault(code, {})[user_id] = websocket
        self.participants[code][user_id] = {"username": username, "role": role}

    def disconnect(self, code: str, user_id: str):
        if code not in self.active_connections:
            return
        self.active_connections[code].pop(user_id, None)
        self.participants[code].pop(user_id, None)
        if not self.active_connections[code]:
            del self.active_connections[code]
            del self.participants[code]

    def get_participants(self, code: str) -> list[dict]:
        """Get list of participants for a room."""
        return [
            {"user_id": uid, "username": info["username"], "role": info["role"]}
            for uid, info in self.participants.get(code, {}).items()
        ]

    def get_role(self, code: str, user_id: str) -> str | None:
        """Get participant role."""
        return self.participants.get(code, {}).get(user_id, {}).get("role")

    def is_host(self, code: str, user_id: str) -> bool:
        return self.get_role(code, user_id) == "host"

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
    """Serialize track with vote count from cached field."""
    return {
        "id": track.id,
        "title": track.title,
        "artist": track.artist,
        "videoId": track.video_id or track.youtube_id,
        "artworkUrl": track.artwork_url,
        "durationSeconds": track.duration_seconds,
        "score": track.vote_count,
        "youtubeId": track.youtube_id,
        "status": track.status,
        "proposedBy": track.proposed_by.username if track.proposed_by else None,
        "proposedByUserId": track.proposed_by_user_id,
        "createdAt": track.created_at.isoformat() if track.created_at else None,
    }


def get_current_track_payload(room: Room, db: Session) -> dict[str, Any] | None:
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
    participants = [
        {"id": 0, "userId": member.user_id, "username": member.user.username, "role": member.role}
        for member in db.scalars(
            select(RoomMember)
            .join(User, User.clerk_user_id == RoomMember.user_id)
            .where(RoomMember.room_id == room.id)
        ).all()
    ]
    # Rooms predating room_members still need their host listed.
    if room.host_id and not any(p["userId"] == room.host_id for p in participants):
        host_user = db.scalar(select(User).where(User.clerk_user_id == room.host_id))
        if host_user:
            participants.insert(0, {
                "id": 0,
                "userId": room.host_id,
                "username": host_user.username,
                "role": "host",
            })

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
        "participants": participants,
    }


def get_user_from_token(token: str, db: Session) -> User | None:
    return resolve_user_from_token(token, db)


def _is_room_member(db: Session, room: Room, user_id: str) -> bool:
    if room.host_id == user_id:
        return True
    member = db.scalar(
        select(RoomMember).where(RoomMember.room_id == room.id, RoomMember.user_id == user_id)
    )
    if member:
        return True
    has_track = db.scalar(
        select(Track).where(Track.room_code == room.code, Track.proposed_by_user_id == user_id)
    )
    return has_track is not None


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
    room.paused_at_position = as_float(
        data.get("pausedAtPosition"), room.paused_at_position
    )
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
    room.paused_at_position = as_float(
        data.get("pausedAtPosition"), room.paused_at_position
    )
    db.commit()
    await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": room.paused_at_position})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_seek(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    position = as_float(data.get("position"), 0.0)
    if position < 0:
        return
    if room.is_playing and room.start_at:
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


async def handle_add_track(code: str, user_id: str, data: dict[str, Any], db: Session) -> str | None:
    """Add a track; return an error code for the sender when it is refused."""
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or not _is_room_member(db, room, user_id):
        return "NOT_A_MEMBER"
    title = str(data.get("title") or "").strip()
    artist = str(data.get("artist") or "Unknown artist").strip() or "Unknown artist"
    video_id = data.get("videoId") or data.get("youtubeId")
    if not title:
        return "MISSING_TITLE"
    if not video_id:
        resolved = await asyncio.to_thread(resolve_track_metadata, title, artist)
        if resolved is None:
            return "TRACK_NOT_FOUND"
        video_id = resolved["video_id"]
        title = resolved["title"]
        artist = resolved["artist"]
    video_id = str(video_id)
    # Check for duplicate in active queue/playing
    existing = db.scalar(
        select(Track)
        .where(Track.room_code == room.code)
        .where(Track.youtube_id == video_id)
        .where(Track.status.in_(("queued", "playing")))
    )
    if existing:
        return "DUPLICATE_TRACK"
    track = Track(
        room_code=room.code,
        title=title,
        artist=artist,
        artwork_url=data.get("artworkUrl") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        duration_seconds=max(0, int(as_float(data.get("durationSeconds"), 0.0))),
        video_id=video_id,
        youtube_id=video_id,
        proposed_by_user_id=user_id,
        status="queued",
        vote_count=0,
    )
    db.add(track)
    db.commit()
    db.refresh(track)
    await broadcast_event(code, "track_added", serialize_track(track, db))
    await broadcast_event(code, "queue_updated", {"queue": [serialize_track(t, db) for t in get_all_room_tracks(db, room.code)]})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))
    return None


async def handle_remove_track(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or not _is_room_member(db, room, user_id):
        return
    # Allow host or proposer to remove
    track_id = str(data.get("trackId") or "")
    if not track_id:
        return
    track = db.scalar(select(Track).where(Track.id == track_id, Track.room_code == code))
    if track is None:
        return
    # Cannot remove currently playing track
    if track.status == "playing":
        return
    # Check permission: host or proposer
    if room.host_id != user_id and track.proposed_by_user_id != user_id:
        return
    db.delete(track)
    db.commit()
    await broadcast_event(code, "track_removed", {"trackId": track_id})
    await broadcast_event(code, "queue_updated", {"queue": [serialize_track(t, db) for t in db.scalars(select(Track).where(Track.room_code == room.code)).all()]})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_skip(code: str, user_id: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    tracks = db.scalars(
        select(Track).where(Track.room_code == code).order_by(Track.created_at.asc())
    ).all()
    playing_index = next((i for i, t in enumerate(tracks) if t.status == "playing"), None)
    next_track = None
    if playing_index is not None:
        for t in tracks[playing_index + 1:]:
            if t.status == "queued":
                next_track = t
                break
    if next_track is None:
        # No current playing track: start first queued by vote score.
        next_track = db.scalar(
            select(Track)
            .where(Track.room_code == code, Track.status == "queued")
            .order_by(Track.vote_count.desc(), Track.created_at.asc())
        )
    for queued in tracks:
        if queued.status == "playing":
            queued.status = "played"
    _vote_skip_state.pop(code, None)
    if next_track is None:
        room.is_playing = False
        room.start_at = None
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
            "videoId": next_track.video_id or next_track.youtube_id or "",
            "startAt": room.start_at,
            "pausedAtPosition": 0.0,
        })
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_toggle_vote(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or not _is_room_member(db, room, user_id):
        return
    track_id = data.get("trackId") or data.get("track_id")
    value = int(as_float(data.get("value"), 0))
    if not track_id or value not in {1, -1}:
        return
    track = db.scalar(
        select(Track)
        .where(Track.id == str(track_id), Track.room_code == room.code)
        .where(Track.status == "queued")
    )
    if track is None:
        return
    existing = db.scalar(
        select(Vote).where(Vote.track_id == str(track_id), Vote.user_id == user_id)
    )
    if existing:
        if existing.value == value:
            db.delete(existing)
            track.vote_count -= value
        else:
            track.vote_count += 2 * value
            existing.value = value
    else:
        db.add(Vote(user_id=user_id, track_id=str(track_id), value=value))
        track.vote_count += value
    db.commit()
    await broadcast_event(code, "vote_changed", {
        "trackId": track_id,
        "voteCount": track.vote_count,
        "value": value,
        "userId": user_id,
    })
    await broadcast_event(code, "queue_updated", {"queue": [serialize_track(t, db) for t in get_all_room_tracks(db, room.code)]})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


# Vote skip state stored in DB via a simple tracking mechanism
# For simplicity, we track in memory with room-code keyed dict
_vote_skip_state: dict[str, set[str]] = defaultdict(set)


async def handle_vote_skip(code: str, user_id: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or not _is_room_member(db, room, user_id):
        return
    members = db.scalars(
        select(RoomMember.user_id).where(RoomMember.room_id == room.id)
    ).all()
    if not members and room.host_id:
        members = [room.host_id]
    if user_id not in members:
        return
    required = max(1, math.ceil(len(members) * 0.5))
    current = db.scalar(
        select(Track).where(Track.room_code == code, Track.status == "playing")
    )
    next_track = db.scalar(
        select(Track)
        .where(Track.room_code == code, Track.status == "queued")
        .order_by(Track.vote_count.desc(), Track.created_at.asc())
    )

    _vote_skip_state[code].add(user_id)
    count = len(_vote_skip_state[code])
    if count >= required:
        _vote_skip_state[code].clear()
        count = 0
        if current:
            current.status = "played"
        if next_track is not None:
            next_track.status = "playing"
            room.is_playing = True
            room.start_at = now_ms()
            room.paused_at_position = 0.0
            db.commit()
            await broadcast_event(code, "SYNC_PLAY", {
                "videoId": next_track.video_id or next_track.youtube_id or "",
                "startAt": room.start_at,
                "pausedAtPosition": 0.0,
            })
        else:
            room.is_playing = False
            room.start_at = None
            room.paused_at_position = 0.0
            db.commit()
            await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": 0.0})
    else:
        db.commit()
    await broadcast_event(code, "SKIP_VOTES_UPDATE", {"count": count, "required": required})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_update_room_settings(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    if "mode" in data and data["mode"] in {"PARTY", "REMOTE"}:
        room.mode = str(data["mode"])
    if "playerUserId" in data:
        player_user_id = data.get("playerUserId")
        if player_user_id in (None, ""):
            room.player_user_id = None
        else:
            target_id = str(player_user_id)
            member = db.scalar(
                select(RoomMember)
                .where(RoomMember.room_id == room.id)
                .where(RoomMember.user_id == target_id)
            )
            is_host_target = room.host_id == target_id
            has_track = db.scalar(
                select(Track)
                .where(Track.room_code == code)
                .where(Track.proposed_by_user_id == target_id)
            )
            if member or is_host_target or has_track:
                room.player_user_id = target_id
    db.commit()
    await broadcast_event(code, "ROOM_SETTINGS_UPDATED", {"mode": room.mode, "playerUserId": room.player_user_id})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_kick_participant(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    target_username = str(data.get("username") or "")
    if not target_username:
        return
    # The target must be a room member, and the host cannot kick themselves.
    target_member = db.scalar(
        select(RoomMember)
        .join(User, User.clerk_user_id == RoomMember.user_id)
        .where(RoomMember.room_id == room.id)
        .where(User.username == target_username)
    )
    if not target_member or target_member.user_id == room.host_id:
        return
    target_id = target_member.user_id
    db.delete(target_member)
    db.commit()
    # Disconnect their WS if connected; remove state first so the resulting
    # disconnect does not emit a second participant_left event.
    if target_id in manager.active_connections.get(code, {}):
        await manager.close_for_user(code, target_id)
    manager.disconnect(code, target_id)
    await broadcast_event(code, "participant_kicked", {"username": target_username})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


def _extract_ws_token(websocket: WebSocket, token: str | None) -> str | None:
    if token:
        return token
    # Browser client sends the Clerk JWT as a Sec-WebSocket-Protocol value.
    header = websocket.headers.get("sec-websocket-protocol") or ""
    for part in header.split(","):
        candidate = part.strip()
        if candidate:
            return candidate
    return None


@router.websocket("/rooms/{code}/ws")
async def websocket_endpoint(websocket: WebSocket, code: str, token: str | None = Query(None)):
    db = SessionLocal()
    username = None
    user_id = None
    subprotocol = None
    try:
        raw_token = _extract_ws_token(websocket, token)
        # If the token came from the subprotocol header, echo it back on accept.
        header = websocket.headers.get("sec-websocket-protocol") or ""
        if raw_token and raw_token in [p.strip() for p in header.split(",") if p.strip()]:
            subprotocol = raw_token
        # Accept before validating: a close sent before accept reaches the
        # browser as 1006, hiding the 4001/4003/4004 reason from the client.
        await websocket.accept(subprotocol=subprotocol)
        if not raw_token:
            await websocket.close(code=4001, reason="Missing token")
            return
        user = get_user_from_token(raw_token, db)
        if not user:
            await websocket.close(code=4001, reason="Invalid token")
            return
        room = db.scalar(select(Room).where(Room.code == code))
        if not room:
            await websocket.close(code=4004, reason="Room not found")
            return
        membership = db.scalar(
            select(RoomMember)
            .where(RoomMember.room_id == room.id)
            .where(RoomMember.user_id == user.clerk_user_id)
        )
        is_host = room.host_id == user.clerk_user_id
        has_track = db.scalar(
            select(Track)
            .where(Track.room_code == code)
            .where(Track.proposed_by_user_id == user.clerk_user_id)
        )
        if not is_host and not membership and not has_track:
            await websocket.close(code=4003, reason="You are not in this room")
            return

        if membership is None:
            membership = RoomMember(
                room_id=room.id, user_id=user.clerk_user_id, role="guest"
            )
            db.add(membership)
        membership.role = "host" if is_host else membership.role
        db.commit()

        username = user.username
        user_id = user.clerk_user_id
        role = "host" if is_host else "guest"
        manager.connect(websocket, code, user_id, username, role)
        await broadcast_event(code, "participant_joined", {"username": username, "role": role, "userId": user_id})
        await websocket.send_text(json.dumps({"event": "ROOM_STATE", "data": room_state_payload(room, db)}))

        while True:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
                continue
            try:
                message = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(message, dict):
                continue
            event = str(message.get("event") or "").upper()
            payload = message.get("data") or {}

            error: str | None = None
            try:
                if event == "HOST_PLAY":
                    await handle_host_play(code, user_id, payload, db)
                elif event == "HOST_PAUSE":
                    await handle_host_pause(code, user_id, payload, db)
                elif event == "HOST_SEEK":
                    await handle_host_seek(code, user_id, payload, db)
                elif event in {"ADD_TRACK", "PROPOSE_TRACK"}:
                    error = await handle_add_track(code, user_id, payload, db)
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
                raise
            except Exception:
                # One failing command must not drop the socket: undo it and tell the sender.
                db.rollback()
                logger.exception("Room %s command %s failed", code, event)
                error = "SERVER_ERROR"
            if error:
                await websocket.send_text(json.dumps({
                    "event": "ERROR",
                    "data": {"action": event, "code": error, "serverTime": now_ms()},
                }))
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Room %s socket failed", code)
        try:
            await websocket.close(code=1011, reason="Internal error")
        except Exception:
            pass
    finally:
        was_connected = False
        if user_id:
            # Only announce leave if this socket is still the active one.
            was_connected = manager.active_connections.get(code, {}).get(user_id) is websocket
            manager.disconnect(code, user_id)
        if was_connected and username:
            await broadcast_event(code, "participant_left", {"username": username})
        db.close()
