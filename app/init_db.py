from app.database import Base, engine
from app.models import (  # noqa: F401
    Playlist,
    PlaylistTrack,
    Room,
    RoomMember,
    Track,
    User,
    Vote,
)

Base.metadata.create_all(engine)
