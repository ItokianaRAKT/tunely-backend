from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if False:  # pragma: no cover
    from app.models.track import Track
    from app.models.user import User


class Room(Base):
    __tablename__ = "rooms"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    code: Mapped[str] = mapped_column(String(12), unique=True, index=True, nullable=False)
    host_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="SET NULL"), nullable=True
    )
    player_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="SET NULL"), nullable=True
    )
    mode: Mapped[str] = mapped_column(String(10), default="PARTY", nullable=False)
    is_playing: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    start_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # epoch ms
    paused_at_position: Mapped[float] = mapped_column(default=0.0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Last time someone joined or left the room's socket; idle rooms expire from it.
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    host: Mapped["User | None"] = relationship(foreign_keys=[host_id])
    tracks: Mapped[list["Track"]] = relationship(
        back_populates="room",
        cascade="all, delete-orphan",
    )
