from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.track import Track
    from app.models.user import User


class Playlist(Base):
    __tablename__ = "playlists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="CASCADE"), nullable=True, index=True
    )

    owner: Mapped["User | None"] = relationship()
    tracks: Mapped[list["Track"]] = relationship(
        secondary="playlist_tracks",
        back_populates="playlists",
    )
