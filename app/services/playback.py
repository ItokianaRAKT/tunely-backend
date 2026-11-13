"""Server-side playback helpers.

The backend owns the playback clock so the T-20s lock can be triggered
without any signal from the client: when a track starts playing we record
when it started and read its duration from InnerTube.
"""

from sqlalchemy.orm import Session

from app.models.track_proposal import TrackProposal
from app.services import innertube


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
