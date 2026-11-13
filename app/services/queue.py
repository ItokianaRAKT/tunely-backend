from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.room import Room
from app.models.track_proposal import TrackProposal


def get_queue(db: Session, room_id: int) -> list[TrackProposal]:
    """Return tracks ordered by vote_count DESC, then created_at ASC.

    A locked next track is pinned to the front: once the T-20s deadline has
    passed its position no longer moves, while the tracks behind it keep
    reordering with the votes.
    """
    tracks = list(
        db.scalars(
            select(TrackProposal)
            .where(TrackProposal.room_id == room_id)
            .where(TrackProposal.status == "queued")
            .order_by(TrackProposal.vote_count.desc(), TrackProposal.created_at.asc())
        ).all()
    )

    room = db.scalar(select(Room).where(Room.id == room_id))
    locked_id = room.locked_next_track_id if room else None
    if locked_id is None:
        return tracks

    for index, track in enumerate(tracks):
        if track.id == locked_id:
            tracks.insert(0, tracks.pop(index))
            break
    return tracks


def is_duplicate_in_queue(db: Session, room_id: int, youtube_id: str) -> bool:
    """Check if a YouTube ID already exists in the active queue."""
    if not youtube_id:
        return False
    existing = db.scalar(
        select(TrackProposal)
        .where(TrackProposal.room_id == room_id)
        .where(TrackProposal.youtube_id == youtube_id)
        .where(TrackProposal.status == "queued")
    )
    return existing is not None
