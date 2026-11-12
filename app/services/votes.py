from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.participant import Participant
from app.models.track_proposal import TrackProposal
from app.models.vote import Vote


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
    # Lock the row so concurrent votes on the same track are serialized and
    # the denormalized vote_count cannot lose updates.
    proposal = db.scalar(
        select(TrackProposal)
        .where(TrackProposal.id == track_id)
        .where(TrackProposal.room_id == participant.room_id)
        .where(TrackProposal.status == "queued")
        .with_for_update()
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found in queue")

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
    try:
        db.commit()
    except IntegrityError:
        # A concurrent request inserted the same vote first: report a conflict
        # instead of an internal error.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "Already liked this track"
                if value == 1
                else "Already disliked this track"
            ),
        ) from None
    return proposal


def clear_vote(db: Session, participant: Participant, track_id: int, value: int) -> TrackProposal:
    """Remove the participant's vote of the given sign on a track.

    Raises 404 if no matching vote exists or if the track is gone.
    Returns the updated proposal so callers can broadcast the new state.
    """
    # Lock the proposal first: it is the shared row whose vote_count must stay
    # consistent with the votes being added or removed.
    proposal = db.scalar(
        select(TrackProposal).where(TrackProposal.id == track_id).with_for_update()
    )
    if not proposal:
        raise HTTPException(status_code=404, detail="Track not found")

    vote = get_participant_vote(db, participant, track_id)
    if not vote or vote.value != value:
        raise HTTPException(
            status_code=404,
            detail="Like not found" if value == 1 else "Dislike not found",
        )

    proposal.vote_count -= value
    db.delete(vote)
    db.commit()
    return proposal
