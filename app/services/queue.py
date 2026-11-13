from sqlalchemy import func, select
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


def is_duplicate_proposal(
    db: Session, room_id: int, title: str, artist: str, youtube_id: str
) -> bool:
    """Check if a proposal already exists in the active queue.

    When a YouTube ID is known it is the dedup key. The frontend often sends
    only a title (and sometimes an artist), so without an ID the comparison
    falls back to a case-insensitive title + artist match.
    """
    query = (
        select(TrackProposal)
        .where(TrackProposal.room_id == room_id)
        .where(TrackProposal.status == "queued")
    )
    if youtube_id:
        existing = db.scalar(query.where(TrackProposal.youtube_id == youtube_id))
    else:
        existing = db.scalar(
            query.where(func.lower(TrackProposal.title) == title.strip().lower()).where(
                func.lower(TrackProposal.artist) == artist.strip().lower()
            )
        )
    return existing is not None
