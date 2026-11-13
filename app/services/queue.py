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


def is_duplicate_proposal(db: Session, room_id: int, title: str, artist: str) -> bool:
    """Check if the song is already queued.

    The frontend only knows the title (and sometimes the artist): the
    videoId is resolved later, when the track's position is locked, so
    duplicates are detected on text alone. The artist is compared only
    when the proposal provides one.
    """
    query = (
        select(TrackProposal)
        .where(TrackProposal.room_id == room_id)
        .where(TrackProposal.status == "queued")
        .where(func.lower(TrackProposal.title) == title.strip().lower())
    )
    artist = artist.strip()
    if artist:
        query = query.where(func.lower(TrackProposal.artist) == artist.lower())
    return db.scalar(query) is not None
