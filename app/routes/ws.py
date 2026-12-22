import asyncio
import json
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.deps import resolve_user_from_token
from app.models.room import Room
from app.models.room_member import RoomMember
from app.models.track import Track
from app.models.user import User
from app.models.vote import Vote
from app.services.innertube import resolve_track_metadata
from app.services.queue import get_queue, get_room_queue

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 16 * 1024
# The next track starts this long after the current one's end, so its last note is heard.
END_GRACE_MS = 1500
ROOM_TTL = timedelta(days=7)
EXPIRY_SWEEP_SECONDS = 3600


def as_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


class ConnectionManager:
    def __init__(self):
        # room code -> user id -> open sockets (one account may use several devices)
        self.active_connections: dict[str, dict[str, set[WebSocket]]] = {}

    def connect(self, websocket: WebSocket, code: str, user_id: str):
        self.active_connections.setdefault(code, {}).setdefault(user_id, set()).add(websocket)

    def disconnect(self, code: str, user_id: str, websocket: WebSocket | None = None) -> bool:
        """Forget one socket (or all of the user's); True when the user has none left."""
        users = self.active_connections.get(code, {})
        sockets = users.get(user_id, set())
        if websocket is None:
            sockets.clear()
        else:
            sockets.discard(websocket)
        if not sockets:
            users.pop(user_id, None)
        if not users:
            self.active_connections.pop(code, None)
        return not sockets

    def sockets(self, code: str) -> list[WebSocket]:
        return [ws for sockets in self.active_connections.get(code, {}).values() for ws in sockets]

    async def close_for_user(
        self, code: str, user_id: str, close_code: int = 4403, reason: str = ""
    ) -> None:
        """Close every socket of one participant (4403 = kicked by the host)."""
        for ws in list(self.active_connections.get(code, {}).get(user_id, ())):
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
    track = db.scalar(select(Track).where(Track.room_code == room.code, Track.status == "playing"))
    if track is None:
        return None
    return serialize_track(track, db)


def room_state_payload(room: Room, db: Session) -> dict[str, Any]:
    queue = [serialize_track(track, db) for track in get_room_queue(db, room.code)]
    # Only people with an open socket: every one of them passed the membership check.
    online = db.scalars(
        select(User).where(User.clerk_user_id.in_(manager.active_connections.get(room.code, {})))
    ).all()
    participants = [
        {
            "id": 0,
            "userId": user.clerk_user_id,
            "username": user.username,
            "role": "host" if user.clerk_user_id == room.host_id else "guest",
        }
        for user in sorted(online, key=lambda u: (u.clerk_user_id != room.host_id, u.username))
    ]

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
    return member is not None


async def broadcast_event(code: str, event: str, data: dict[str, Any] | None = None):
    payload = {"event": event, "data": {**(data or {}), "serverTime": now_ms()}}
    for ws in manager.sockets(code):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            pass


async def handle_host_play(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    track = None
    track_id = data.get("trackId")
    if track_id:
        track = db.scalar(select(Track).where(Track.id == str(track_id), Track.room_code == code))
    if track is None and data.get("videoId"):
        track = db.scalar(
            select(Track).where(Track.room_code == code, Track.video_id == str(data.get("videoId")))
        )
    if track is not None:
        if track.status != "playing":
            # Skip votes were cast against the track that is being replaced.
            _vote_skip_state.pop(code, None)
        for other in db.scalars(
            select(Track).where(Track.room_code == code, Track.status == "playing")
        ).all():
            if other.id != track.id:
                other.status = "queued"
        track.status = "playing"
    position = max(0.0, as_float(data.get("pausedAtPosition"), room.paused_at_position))
    room.is_playing = True
    # Clients play from (now - startAt), so the resume offset is folded into startAt.
    room.start_at = now_ms() - int(position * 1000)
    room.paused_at_position = position
    db.commit()
    schedule_advance(code, room, db)
    await broadcast_event(
        code,
        "SYNC_PLAY",
        {
            "videoId": data.get("videoId") or (track.video_id if track else None) or "",
            "startAt": room.start_at,
            "pausedAtPosition": room.paused_at_position,
        },
    )
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_host_pause(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    room.is_playing = False
    room.paused_at_position = as_float(data.get("pausedAtPosition"), room.paused_at_position)
    db.commit()
    schedule_advance(code, room, db)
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
        schedule_advance(code, room, db)
        current = get_current_track_payload(room, db)
        await broadcast_event(
            code,
            "SYNC_PLAY",
            {
                "videoId": (current or {}).get("videoId") or "",
                "startAt": room.start_at,
                "pausedAtPosition": 0.0,
            },
        )
    else:
        room.paused_at_position = position
        db.commit()
        await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": position})
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_add_track(
    code: str, user_id: str, data: dict[str, Any], db: Session
) -> str | None:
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
        # Only the video comes from YouTube: the iTunes title and artist stay.
        video_id = resolved["video_id"]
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
    await broadcast_event(
        code,
        "queue_updated",
        {"queue": [serialize_track(t, db) for t in get_room_queue(db, room.code)]},
    )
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
    await broadcast_event(
        code,
        "queue_updated",
        {"queue": [serialize_track(t, db) for t in get_room_queue(db, room.code)]},
    )
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def advance_queue(code: str, room: Room, db: Session) -> None:
    """End the current track and start the top of the queue, or stop when it is empty."""
    waiting = get_queue(db, code)
    next_track = waiting[0] if waiting else None
    for playing in db.scalars(
        select(Track).where(Track.room_code == code, Track.status == "playing")
    ).all():
        playing.status = "played"
    _vote_skip_state.pop(code, None)
    room.paused_at_position = 0.0
    if next_track is None:
        room.is_playing = False
        room.start_at = None
        db.commit()
        schedule_advance(code, room, db)
        await broadcast_event(code, "SYNC_PAUSE", {"pausedAtPosition": 0.0})
        return
    next_track.status = "playing"
    room.is_playing = True
    room.start_at = now_ms()
    db.commit()
    schedule_advance(code, room, db)
    await broadcast_event(
        code,
        "SYNC_PLAY",
        {
            "videoId": next_track.video_id or next_track.youtube_id or "",
            "startAt": room.start_at,
            "pausedAtPosition": 0.0,
        },
    )


_advance_tasks: dict[str, asyncio.Task] = {}


def schedule_advance(code: str, room: Room, db: Session) -> None:
    """(Re)arm the timer that moves the room to its next track when the current one ends."""
    previous = _advance_tasks.pop(code, None)
    if previous is not None and previous is not asyncio.current_task():
        previous.cancel()
    current = db.scalar(select(Track).where(Track.room_code == code, Track.status == "playing"))
    if not room.is_playing or room.start_at is None or current is None:
        return
    if current.duration_seconds <= 0:
        return
    end_at = room.start_at + current.duration_seconds * 1000 + END_GRACE_MS
    _advance_tasks[code] = asyncio.create_task(
        _advance_when_ended(code, current.id, room.start_at, max(0.0, (end_at - now_ms()) / 1000))
    )


async def _advance_when_ended(code: str, track_id: str, start_at: int, delay: float) -> None:
    await asyncio.sleep(delay)
    db = SessionLocal()
    try:
        room = db.scalar(select(Room).where(Room.code == code))
        current = db.scalar(select(Track).where(Track.room_code == code, Track.status == "playing"))
        # A pause, seek or skip since then re-armed this timer: only act on the same playback.
        if (
            room is not None
            and room.is_playing
            and room.start_at == start_at
            and current is not None
            and current.id == track_id
        ):
            await advance_queue(code, room, db)
            await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))
    except Exception:
        logger.exception("Room %s auto-advance failed", code)
    finally:
        db.close()
        if _advance_tasks.get(code) is asyncio.current_task():
            _advance_tasks.pop(code, None)


def resume_advance_timers() -> None:
    """Re-arm the timers of rooms that were playing when the server restarted."""
    with SessionLocal() as db:
        for room in db.scalars(select(Room).where(Room.is_playing.is_(True))).all():
            schedule_advance(room.code, room, db)


async def handle_host_skip(code: str, user_id: str, data: dict[str, Any], db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or room.host_id != user_id:
        return
    track_id = data.get("trackId")
    if track_id:
        current = db.scalar(select(Track).where(Track.room_code == code, Track.status == "playing"))
        # A late skip aimed at a track that already ended must not skip the next one.
        if current is None or current.id != str(track_id):
            return
    await advance_queue(code, room, db)
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


async def handle_track_duration(code: str, user_id: str, data: dict[str, Any], db: Session):
    """The device playing the audio reports the video's real length (a clip can outlast iTunes')."""
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or user_id not in {room.host_id, room.player_user_id}:
        return
    duration = int(as_float(data.get("durationSeconds"), 0.0))
    track = db.scalar(
        select(Track).where(
            Track.id == str(data.get("trackId") or ""),
            Track.room_code == code,
            Track.status == "playing",
        )
    )
    if track is None or not 0 < duration <= 4 * 3600 or track.duration_seconds == duration:
        return
    track.duration_seconds = duration
    db.commit()
    schedule_advance(code, room, db)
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
    await broadcast_event(
        code,
        "vote_changed",
        {
            "trackId": track_id,
            "voteCount": track.vote_count,
            "value": value,
            "userId": user_id,
        },
    )
    await broadcast_event(
        code,
        "queue_updated",
        {"queue": [serialize_track(t, db) for t in get_room_queue(db, room.code)]},
    )
    await broadcast_event(code, "ROOM_STATE", room_state_payload(room, db))


# room code -> users who voted to skip the current track (in memory: single worker)
_vote_skip_state: dict[str, set[str]] = defaultdict(set)


async def handle_vote_skip(code: str, user_id: str, db: Session):
    room = db.scalar(select(Room).where(Room.code == code))
    if room is None or not _is_room_member(db, room, user_id):
        return
    # The majority is taken among people still connected; votes of those who left drop.
    online = set(manager.active_connections.get(code, {}))
    if user_id not in online:
        return
    required = max(1, math.ceil(len(online) * 0.5))
    _vote_skip_state[code] &= online
    _vote_skip_state[code].add(user_id)
    count = len(_vote_skip_state[code])
    if count >= required:
        count = 0
        await advance_queue(code, room, db)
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
            if _is_room_member(db, room, target_id):
                room.player_user_id = target_id
    db.commit()
    await broadcast_event(
        code, "ROOM_SETTINGS_UPDATED", {"mode": room.mode, "playerUserId": room.player_user_id}
    )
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
        # Membership only: a kicked or departed user is out even if they proposed tracks.
        if not is_host and not membership:
            await websocket.close(code=4003, reason="You are not in this room")
            return

        if membership is None:
            membership = RoomMember(room_id=room.id, user_id=user.clerk_user_id, role="guest")
            db.add(membership)
        membership.role = "host" if is_host else membership.role
        room.last_activity_at = func.now()
        db.commit()

        username = user.username
        user_id = user.clerk_user_id
        role = "host" if is_host else "guest"
        manager.connect(websocket, code, user_id)
        await broadcast_event(
            code, "participant_joined", {"username": username, "role": role, "userId": user_id}
        )
        await websocket.send_text(
            json.dumps({"event": "ROOM_STATE", "data": room_state_payload(room, db)})
        )
        # Between messages the session must hold no connection and no cached rows:
        # a socket lives for hours, and other sessions change the room meanwhile.
        db.close()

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
                    await handle_host_skip(code, user_id, payload, db)
                elif event == "TRACK_DURATION":
                    await handle_track_duration(code, user_id, payload, db)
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
                await websocket.send_text(
                    json.dumps(
                        {
                            "event": "ERROR",
                            "data": {"action": event, "code": error, "serverTime": now_ms()},
                        }
                    )
                )
            db.close()
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Room %s socket failed", code)
        try:
            await websocket.close(code=1011, reason="Internal error")
        except Exception:
            pass
    finally:
        left = False
        # A kicked socket is already unregistered; other devices keep the user present.
        if user_id and websocket in manager.active_connections.get(code, {}).get(user_id, ()):
            left = manager.disconnect(code, user_id, websocket)
        if left and username:
            await broadcast_event(code, "participant_left", {"username": username})
        if user_id:
            try:
                # The 7-day expiry counts from the last time someone was in the room.
                db.execute(
                    update(Room).where(Room.code == code).values(last_activity_at=func.now())
                )
                db.commit()
            except Exception:
                logger.exception("Room %s activity update failed", code)
        db.close()


def expire_idle_rooms(db: Session) -> list[str]:
    """Delete rooms nobody has opened for ROOM_TTL; a room with a connected socket stays."""
    cutoff = datetime.now(UTC) - ROOM_TTL
    rooms = db.scalars(select(Room).where(Room.last_activity_at < cutoff)).all()
    expired = [room for room in rooms if room.code not in manager.active_connections]
    for room in expired:
        db.delete(room)
    db.commit()
    return [room.code for room in expired]


def _expire_idle_rooms_once() -> list[str]:
    with SessionLocal() as db:
        return expire_idle_rooms(db)


async def expire_idle_rooms_forever() -> None:
    while True:
        try:
            expired = await asyncio.to_thread(_expire_idle_rooms_once)
            if expired:
                logger.info("Expired %d idle rooms", len(expired))
        except Exception:
            logger.exception("Idle room expiry failed")
        await asyncio.sleep(EXPIRY_SWEEP_SECONDS)
