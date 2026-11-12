from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.participant import Participant
from app.models.track_proposal import TrackProposal
from app.models.vote import Vote


def get_queued_proposal(db: Session, participant: Participant, track_id: int) -> TrackProposal:
    """Return the proposal only if it exists, belongs to the room and is queued."""
    proposal = db.scalar(
        select(TrackProposal)
        .where(TrackProposal.id == track_id)
        .where(TrackProposal.room_id == participant.room_id)
        .where(TrackProposal.status == "queued")
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found in queue")
    return proposal


def get_participant_vote(db: Session, participant: Participant, track_id: int) -> Vote | None:
    return db.scalar(
        select(Vote)
        .where(Vote.proposal_id == track_id)
        .where(Vote.user_id == participant.id)
    )


def set_vote(db: Session, participant: Participant, track_id: int, value: int) -> TrackProposal:
    """Create or switch the participant's vote on a queued track.

    Raises 404 if the track is not queued and 409 if the same vote already exists.
    Returns the updated proposal so callers can broadcast the new state.
    """
    proposal = get_queued_proposal(db, participant, track_id)

    vote = get_participant_vote(db, participant, track_id)
    if vote:
        if vote.value == value:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Already liked this track"
                    if value == 1
                    else "Already disliked this track"
                ),
            )
        proposal.vote_count += 2 * value
        vote.value = value
    else:
        db.add(Vote(proposal_id=track_id, user_id=participant.id, value=value))
        proposal.vote_count += value
    db.commit()
    return proposal


def clear_vote(db: Session, participant: Participant, track_id: int, value: int) -> TrackProposal:
    """Remove the participant's vote of the given sign on a track.

    Raises 404 if no matching vote exists or if the track is gone.
    Returns the updated proposal so callers can broadcast the new state.
    """
    vote = get_participant_vote(db, participant, track_id)
    if not vote or vote.value != value:
        raise HTTPException(
            status_code=404,
            detail="Like not found" if value == 1 else "Dislike not found",
        )

    proposal = db.scalar(select(TrackProposal).where(TrackProposal.id == track_id))
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found")

    proposal.vote_count -= value
    db.delete(vote)
    db.commit()
    return proposal
