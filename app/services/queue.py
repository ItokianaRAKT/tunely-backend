from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.track import Track


def get_queue(db: Session, room_code: str) -> list[Track]:
    """Return tracks ordered by vote_count DESC, then created_at ASC."""
    return list(
        db.scalars(
            select(Track)
            .where(Track.room_code == room_code)
            .where(Track.status == "queued")
            .order_by(Track.vote_count.desc(), Track.created_at.asc())
        ).all()
    )


def get_room_queue(db: Session, room_code: str) -> list[Track]:
    """Live room queue: the playing track first, then the queue in play order."""
    playing = db.scalars(
        select(Track).where(Track.room_code == room_code, Track.status == "playing")
    ).all()
    return [*playing, *get_queue(db, room_code)]


def is_duplicate_in_queue(db: Session, room_code: str, youtube_id: str) -> bool:
    """Check if a YouTube ID already exists in the active queue."""
    existing = db.scalar(
        select(Track)
        .where(Track.room_code == room_code)
        .where(Track.youtube_id == youtube_id)
        .where(Track.status == "queued")
    )
    return existing is not None


def get_current_track(db: Session, room_code: str) -> Track | None:
    """Get the currently playing track."""
    return db.scalar(
        select(Track)
        .where(Track.room_code == room_code)
        .where(Track.status == "playing")
    )


def get_all_room_tracks(db: Session, room_code: str) -> list[Track]:
    """Get all tracks for a room ordered by creation time."""
    return list(
        db.scalars(
            select(Track)
            .where(Track.room_code == room_code)
            .order_by(Track.created_at.asc())
        ).all()
    )
