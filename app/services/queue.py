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
