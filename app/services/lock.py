"""T-20s lock: freeze the next track before the current one ends.

The backend triggers this on its own from the playback clock, no client
signal involved. When the deadline passes the next track is pinned, and
only then is its video id resolved from the title/artist text.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.room import Room
from app.models.track_proposal import TrackProposal
from app.services import innertube
from app.services.queue import get_queue

LOCK_LEAD_SECONDS = 20


def as_utc(value: datetime | None) -> datetime | None:
    """Normalize a stored timestamp.

    PostgreSQL returns aware datetimes while SQLite returns naive ones, so a
    naive value is read as UTC rather than raising on comparison.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def current_track(db: Session, room: Room) -> TrackProposal | None:
    """Fetch the playing track by id, without relying on a lazy load."""
    if room.current_track_id is None:
        return None
    return db.get(TrackProposal, room.current_track_id)


def lock_deadline(db: Session, room: Room) -> datetime | None:
    """Instant at which the next track must be locked, or None if unknown."""
    started_at = as_utc(room.playback_started_at)
    if started_at is None or room.is_paused:
        return None
    track = current_track(db, room)
    if track is None or track.duration_seconds is None:
        return None
    return started_at + timedelta(
        seconds=max(0, track.duration_seconds - LOCK_LEAD_SECONDS)
    )


def is_lock_due(db: Session, room: Room, now: datetime | None = None) -> bool:
    """True when the T-20s deadline has passed and nothing is locked yet."""
    if room.locked_next_track_id is not None:
        return False
    deadline = lock_deadline(db, room)
    if deadline is None:
        return False
    moment = as_utc(now) or datetime.now(UTC)
    return moment >= deadline


def lock_next_track(db: Session, room: Room) -> TrackProposal | None:
    """Pin the current head of the queue as the next track.

    Returns None when the queue is empty. The lock only freezes that track:
    the rest of the queue keeps reordering with the votes.
    """
    queue = get_queue(db, room.id)
    if not queue:
        return None

    locked = queue[0]
    room.locked_next_track_id = locked.id
    db.commit()
    return locked


async def resolve_locked_track(db: Session, track: TrackProposal) -> str | None:
    """Fill a missing video id from the title/artist text.

    Only called once the track is locked, so InnerTube is hit solely for the
    track that is about to play. Returns the video id, or None when it could
    not be resolved. A track that already has an id is returned untouched.
    """
    if track.youtube_id:
        return track.youtube_id
    try:
        video = await innertube.search_video(track.title, track.artist)
    except innertube.InnerTubeError:
        return None
    if video is None:
        return None

    track.youtube_id = video.video_id
    if track.duration_seconds is None and video.duration_seconds is not None:
        track.duration_seconds = video.duration_seconds
    db.commit()
    return track.youtube_id


def due_rooms(db: Session, now: datetime | None = None) -> list[Room]:
    """Active rooms whose playback clock reached the lock deadline."""
    rooms = db.scalars(
        select(Room)
        .where(Room.is_active.is_(True))
        .where(Room.current_track_id.is_not(None))
        .where(Room.locked_next_track_id.is_(None))
        .where(Room.is_paused.is_(False))
        .where(Room.playback_started_at.is_not(None))
    ).all()
    return [room for room in rooms if is_lock_due(db, room, now)]
