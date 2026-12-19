import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if False:  # pragma: no cover
    from app.models.playlist import Playlist
    from app.models.room import Room
    from app.models.user import User
    from app.models.vote import Vote


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    room_code: Mapped[str | None] = mapped_column(
        String(12), ForeignKey("rooms.code", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    artist: Mapped[str] = mapped_column(String(255), nullable=False)
    artwork_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    video_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    youtube_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    added_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="CASCADE"), nullable=True
    )
    proposed_by_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    vote_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    room: Mapped["Room | None"] = relationship(back_populates="tracks")
    added_by: Mapped["User | None"] = relationship(foreign_keys=[added_by_user_id])
    proposed_by: Mapped["User | None"] = relationship(foreign_keys=[proposed_by_user_id])

    @property
    def proposed_by_username(self) -> str | None:
        return self.proposed_by.username if self.proposed_by else None
    playlists: Mapped[list["Playlist"]] = relationship(
        secondary="playlist_tracks",
        back_populates="tracks",
    )
    votes: Mapped[list["Vote"]] = relationship(back_populates="track", cascade="all, delete-orphan")
