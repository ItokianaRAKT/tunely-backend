from app.database import engine, Base
from app.models import (  # noqa: F401
    Playlist,
    Track,
    PlaylistTrack,
    User,
    Room,
    Participant,
    TrackProposal,
    Vote,
)

Base.metadata.create_all(engine)