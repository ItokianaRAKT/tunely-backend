"""Server-side playback helpers.

The backend owns the playback clock so the T-20s lock can be triggered
without any signal from the client: when a track starts playing we record
when it started and read its duration from InnerTube. Pausing freezes that
clock, and resuming shifts it forward by the paused duration so the lock
deadline keeps counting real listening time.
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models.room import Room
from app.models.track_proposal import TrackProposal
from app.services import innertube


def as_utc(value: datetime | None) -> datetime | None:
    """Normalize a stored timestamp.

    PostgreSQL returns aware datetimes while SQLite returns naive ones, so a
    naive value is read as UTC rather than raising on comparison.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def pause_playback(db: Session, room: Room, now: datetime | None = None) -> bool:
    """Freeze the playback clock. Returns False when there is nothing to pause."""
    if room.is_paused or room.playback_started_at is None:
        return False
    room.is_paused = True
    room.paused_at = as_utc(now) or datetime.now(UTC)
    db.commit()
    return True


def resume_playback(db: Session, room: Room, now: datetime | None = None) -> bool:
    """Unfreeze the clock, shifting it forward by the paused duration.

    Returns False when the room is not paused. The shift keeps the remaining
    playback time intact, so the T-20s deadline stays correct after a pause.
    """
    if not room.is_paused or room.paused_at is None:
        return False

    moment = as_utc(now) or datetime.now(UTC)
    started_at = as_utc(room.playback_started_at)
    if started_at is not None:
        room.playback_started_at = started_at + (moment - as_utc(room.paused_at))
    room.is_paused = False
    room.paused_at = None
    db.commit()
    return True


async def load_duration(db: Session, track: TrackProposal) -> int | None:
    """Read the track duration from InnerTube the first time it plays.

    A track that already carries a video id is measured through the player
    endpoint. A track that only has text is searched, and the id found by the
    search is kept so the next track can be played without another lookup.

    Failures are swallowed: an unknown duration simply means the room will
    not be locked at T-20s. Returns the duration in seconds, or None.
    """
    if track.duration_seconds is not None:
        return track.duration_seconds

    if track.youtube_id:
        try:
            video = await innertube.get_video(track.youtube_id)
        except innertube.InnerTubeError:
            video = None
        if video is not None:
            track.duration_seconds = video.duration_seconds
            db.commit()
            return track.duration_seconds
        return None

    try:
        video = await innertube.search_video(track.title, track.artist)
    except innertube.InnerTubeError:
        return None
    if video is None:
        return None

    track.youtube_id = video.video_id
    track.duration_seconds = video.duration_seconds
    db.commit()
    return track.duration_seconds
