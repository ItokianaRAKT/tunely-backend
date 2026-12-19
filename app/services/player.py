from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.room import Room
from app.models.track import Track
from app.services.queue import get_queue


def skip_to_next(db: Session, room: Room) -> Track | None:
    """Mark current track as played, set next as playing. Returns the new current track."""
    current = get_current_track(db, room.code)
    if current:
        current.status = "played"

    queue = get_queue(db, room.code)

    if queue:
        next_track = queue[0]
        next_track.status = "playing"
        room.is_playing = True
        db.commit()
        return next_track
    else:
        room.is_playing = False
        db.commit()
        return None


def get_current_track(db: Session, room_code: str) -> Track | None:
    """Get the currently playing track."""
    return db.scalar(
        select(Track)
        .where(Track.room_code == room_code)
        .where(Track.status == "playing")
    )
