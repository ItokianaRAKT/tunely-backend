from app.database import Base, SessionLocal, engine
from app.models import Room, TrackProposal
from app.models.participant import Participant
from app.services.player import skip_to_next
from app.services.queue import get_queue, is_duplicate_proposal


def _db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _setup_room(db):
    room = Room(name="Test", code="ABC123", is_active=True)
    db.add(room)
    db.flush()
    host = Participant(username="host", room_id=room.id, role="host")
    db.add(host)
    db.flush()
    room.created_by = host.id
    db.commit()
    return room


def test_queue_orders_by_votes_then_created_at():
    for db in _db():
        room = _setup_room(db)
        t1 = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="A", artist="x", youtube_id="a", vote_count=1)
        t2 = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="B", artist="x", youtube_id="b", vote_count=3)
        t3 = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="C", artist="x", youtube_id="c", vote_count=1)
        db.add_all([t1, t2, t3])
        db.commit()

        queue = get_queue(db, room.id)
        assert [t.title for t in queue] == ["B", "A", "C"]


def test_queue_excludes_non_queued_tracks():
    for db in _db():
        room = _setup_room(db)
        played = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="Played", artist="x", youtube_id="p", status="played")
        queued = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="Queued", artist="x", youtube_id="q")
        db.add_all([played, queued])
        db.commit()
        assert [t.title for t in get_queue(db, room.id)] == ["Queued"]


def test_is_duplicate_proposal():
    for db in _db():
        room = _setup_room(db)
        db.add(TrackProposal(room_id=room.id, proposed_by=room.created_by, title="A", artist="x", youtube_id="dup", vote_count=0))
        db.commit()
        assert is_duplicate_proposal(db, room.id, "Whatever", "y", "dup") is True
        assert is_duplicate_proposal(db, room.id, "Whatever", "y", "nope") is False
        # No YouTube ID: dedup falls back to title + artist, case-insensitively.
        assert is_duplicate_proposal(db, room.id, "a", "X", "") is True
        assert is_duplicate_proposal(db, room.id, "a", "y", "") is False


def test_skip_to_next_returns_new_current():
    for db in _db():
        room = _setup_room(db)
        first = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="First", artist="x", youtube_id="1")
        second = TrackProposal(room_id=room.id, proposed_by=room.created_by, title="Second", artist="x", youtube_id="2")
        db.add_all([first, second])
        db.commit()

        room.current_track_id = first.id
        first.status = "playing"
        db.commit()

        next_track = skip_to_next(db, room)
        assert next_track is second
        assert first.status == "played"
        assert second.status == "playing"
        assert room.current_track_id == second.id


def test_skip_to_next_with_empty_queue_clears_current():
    for db in _db():
        room = _setup_room(db)
        assert skip_to_next(db, room) is None
        assert room.current_track_id is None