from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if False:  # pragma: no cover
    from app.models.participant import Participant
    from app.models.track import Track
    from app.models.track_proposal import TrackProposal
    from app.models.user import User


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (
        UniqueConstraint("user_id", "track_id", name="uq_vote_user_track"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str | int] = mapped_column(
        ForeignKey("users.clerk_user_id", ondelete="CASCADE"), nullable=False
    )
    track_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("tracks.id", ondelete="CASCADE"), nullable=True
    )
    proposal_id: Mapped[int | None] = mapped_column(
        ForeignKey("track_proposals.id", ondelete="CASCADE"), nullable=True
    )
    value: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship()
    track: Mapped["Track | None"] = relationship(back_populates="votes")
    proposal: Mapped["TrackProposal | None"] = relationship(back_populates="votes")
