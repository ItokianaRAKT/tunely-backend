import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Room, TrackProposal
from app.services import innertube, lock
from app.services.innertube import VideoResult
from app.services.player import skip_to_next
from tests.conftest import auth_headers, register_user


def make_room(client, tracks, prefix="lk"):
    register_user(client, f"{prefix}@example.com", f"{prefix}host")
    host = auth_headers(client, f"{prefix}@example.com")
    room = client.post("/rooms/", json={"name": "Lock"}, headers=host).json()

    ids = []
    for index, youtube_id in enumerate(tracks, start=1):
        track = client.post(
            f"/rooms/{room['code']}/tracks",
            json={"title": f"Song {index}", "artist": "Artist", "youtube_id": youtube_id},
            headers=host,
        ).json()
        ids.append(track["id"])
    return room, host, ids


def start_playback(room_id, duration=100, started_at=None, paused=False):
    """Drive the room into a playing state with a known clock."""
    db = SessionLocal()
    try:
        db_room = db.get(Room, room_id)
        skip_to_next(db, db_room)
        db.refresh(db_room)

        current = db.get(TrackProposal, db_room.current_track_id)
        current.duration_seconds = duration
        db_room.playback_started_at = started_at or (
            datetime.now(UTC) - timedelta(seconds=10)
        )
        db_room.is_paused = paused
        db.commit()
        return db_room.current_track_id
    finally:
        db.close()


@contextmanager
def open_room(room_id):
    """Yield (db, room) with the session still open for lazy-free reads."""
    db = SessionLocal()
    try:
        yield db, db.get(Room, room_id)
    finally:
        db.close()


def test_queue_is_ordered_by_votes_without_lock(client):
    room, host, ids = make_room(client, ["LK0001", "LK0002"])

    client.post(f"/rooms/{room['code']}/tracks/{ids[1]}/like", headers=host)
    db = SessionLocal()
    try:
        queued = [t.id for t in lock.get_queue(db, room["id"])]
    finally:
        db.close()
    assert queued == [ids[1], ids[0]]


def test_locked_track_is_pinned_to_front(client):
    room, host, ids = make_room(client, ["LK0011", "LK0012"])

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        locked = lock.lock_next_track(db, db_room)
        assert locked.id == ids[0]

        # A later vote would normally move the second track to the front.
        queued = [t.id for t in lock.get_queue(db, room["id"])]
    finally:
        db.close()

    client.post(f"/rooms/{room['code']}/tracks/{ids[1]}/like", headers=host)
    client.post(f"/rooms/{room['code']}/tracks/{ids[1]}/like", headers=host)

    db = SessionLocal()
    try:
        queued_after = [t.id for t in lock.get_queue(db, room["id"])]
    finally:
        db.close()

    assert queued == [ids[0], ids[1]]
    # The locked track stays first while the tracks behind keep their votes.
    assert queued_after[0] == ids[0]
    assert queued_after[1] == ids[1]


def test_lock_does_not_reorder_tracks_behind(client):
    room, host, ids = make_room(client, ["LK0021", "LK0022", "LK0023"])

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        lock.lock_next_track(db, db_room)
    finally:
        db.close()

    client.post(f"/rooms/{room['code']}/tracks/{ids[2]}/like", headers=host)
    client.post(f"/rooms/{room['code']}/tracks/{ids[2]}/like", headers=host)
    client.post(f"/rooms/{room['code']}/tracks/{ids[1]}/dislike", headers=host)

    db = SessionLocal()
    try:
        queued = [t.id for t in lock.get_queue(db, room["id"])]
    finally:
        db.close()

    assert queued[0] == ids[0]
    assert queued[1] == ids[2]
    assert queued[2] == ids[1]


def test_lock_on_empty_queue_returns_none(client):
    register_user(client, "lkn@example.com", "lkn")
    host = auth_headers(client, "lkn@example.com")
    room = client.post("/rooms/", json={"name": "Empty"}, headers=host).json()

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        assert lock.lock_next_track(db, db_room) is None
        assert db_room.locked_next_track_id is None
    finally:
        db.close()


def test_lock_deadline_is_start_plus_duration_minus_20(client):
    room, _, _ = make_room(client, ["LK0031"], prefix="lkd")
    start_playback(room["id"], duration=100)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        deadline = lock.lock_deadline(db, db_room)
        assert deadline is not None
        assert deadline == lock.as_utc(db_room.playback_started_at) + timedelta(
            seconds=80
        )
    finally:
        db.close()


def test_no_deadline_without_duration(client):
    room, _, _ = make_room(client, ["LK0041"], prefix="lknod")
    start_playback(room["id"], duration=None)

    with open_room(room["id"]) as (db, db_room):
        assert lock.lock_deadline(db, db_room) is None
        assert lock.is_lock_due(db, db_room) is False


def test_no_deadline_without_playback(client):
    room, _, _ = make_room(client, ["LK0051"], prefix="lknp")
    with open_room(room["id"]) as (db, db_room):
        assert lock.lock_deadline(db, db_room) is None
        assert lock.is_lock_due(db, db_room) is False


def test_no_lock_while_paused(client):
    room, _, _ = make_room(client, ["LK0061"], prefix="lkp")
    start_playback(room["id"], duration=100, paused=True)

    with open_room(room["id"]) as (db, db_room):
        assert lock.lock_deadline(db, db_room) is None
        assert lock.is_lock_due(db, db_room) is False


def test_lock_not_due_before_deadline(client):
    room, _, _ = make_room(client, ["LK0071"], prefix="lkpre")
    start_playback(room["id"], duration=100, started_at=datetime.now(UTC))

    with open_room(room["id"]) as (db, db_room):
        assert lock.is_lock_due(db, db_room) is False


def test_lock_due_after_deadline(client):
    room, _, _ = make_room(client, ["LK0081"], prefix="lkpost")
    start_playback(
        room["id"],
        duration=100,
        started_at=datetime.now(UTC) - timedelta(seconds=90),
    )

    with open_room(room["id"]) as (db, db_room):
        assert lock.is_lock_due(db, db_room) is True


def test_lock_not_due_when_already_locked(client):
    room, _, ids = make_room(client, ["LK0091", "LK0092"], prefix="lkdone")
    start_playback(
        room["id"],
        duration=100,
        started_at=datetime.now(UTC) - timedelta(seconds=90),
    )

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        locked = lock.lock_next_track(db, db_room)
        assert locked is not None
        assert locked.id == ids[1]
    finally:
        db.close()

    with open_room(room["id"]) as (db, db_room):
        assert lock.is_lock_due(db, db_room) is False


def test_due_rooms_only_returns_ready_active_rooms(client):
    ready, _, _ = make_room(client, ["LK0101"], prefix="lkready")
    start_playback(
        ready["id"],
        duration=100,
        started_at=datetime.now(UTC) - timedelta(seconds=90),
    )

    early, _, _ = make_room(client, ["LK0102"], prefix="lkearly")
    start_playback(early["id"], duration=100, started_at=datetime.now(UTC))

    paused, _, _ = make_room(client, ["LK0103"], prefix="lkpaused")
    start_playback(
        paused["id"],
        duration=100,
        started_at=datetime.now(UTC) - timedelta(seconds=90),
        paused=True,
    )

    idle, _, _ = make_room(client, ["LK0104"], prefix="lkidle")

    db = SessionLocal()
    try:
        due = {room.id for room in lock.due_rooms(db)}
    finally:
        db.close()

    assert due == {ready["id"]}


async def _fake_search(title, artist, expected_duration=None):
    return VideoResult(
        video_id="LOCKED1", title=title, channel=artist, duration_seconds=150
    )


def test_resolve_filled_id_without_calling_inner_tube(client, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("must not search when an id already exists")

    monkeypatch.setattr(innertube, "search_video", fail)

    room, _, _ = make_room(client, ["LK0201"], prefix="lkres")
    db = SessionLocal()
    try:
        track = db.get(TrackProposal, _first_track_id(db, room["id"]))
        assert asyncio.run(lock.resolve_locked_track(db, track)) == "LK0201"
    finally:
        db.close()


def test_resolve_searches_text_only_track_after_lock(client, monkeypatch):
    monkeypatch.setattr(innertube, "search_video", _fake_search)

    room, _, _ = make_room(client, ["LK0202"], prefix="lkres2")
    db = SessionLocal()
    try:
        track = db.get(TrackProposal, _first_track_id(db, room["id"]))
        track.youtube_id = ""
        track.duration_seconds = None
        db.commit()

        resolved = asyncio.run(lock.resolve_locked_track(db, track))
        assert resolved == "LOCKED1"
        assert track.youtube_id == "LOCKED1"
        assert track.duration_seconds == 150
    finally:
        db.close()


def test_resolve_passes_official_duration_to_search(client, monkeypatch):
    captured = {}

    async def spy(title, artist, expected_duration=None):
        captured["expected"] = expected_duration
        return VideoResult(
            video_id="SPY001", title=title, channel=artist, duration_seconds=213
        )

    monkeypatch.setattr(innertube, "search_video", spy)

    room, host, _ = make_room(client, ["LK0207"], prefix="lkspy")
    text_only = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Official Song", "artist": "Artist", "duration_seconds": 214},
        headers=host,
    ).json()

    db = SessionLocal()
    try:
        track = db.get(TrackProposal, text_only["id"])
        assert asyncio.run(lock.resolve_locked_track(db, track)) == "SPY001"
        assert captured["expected"] == 214
        assert track.duration_seconds == 214
    finally:
        db.close()


def test_resolve_returns_none_when_search_fails(client, monkeypatch):
    async def boom(title, artist, expected_duration=None):
        raise innertube.InnerTubeError("offline")

    monkeypatch.setattr(innertube, "search_video", boom)

    room, _, _ = make_room(client, ["LK0203"], prefix="lkres3")
    db = SessionLocal()
    try:
        track = db.get(TrackProposal, _first_track_id(db, room["id"]))
        track.youtube_id = ""
        db.commit()

        assert asyncio.run(lock.resolve_locked_track(db, track)) is None
        assert track.youtube_id == ""
    finally:
        db.close()


def test_resolve_returns_none_when_no_match(client, monkeypatch):
    async def none(title, artist, expected_duration=None):
        return None

    monkeypatch.setattr(innertube, "search_video", none)

    room, _, _ = make_room(client, ["LK0204"], prefix="lkres4")
    db = SessionLocal()
    try:
        track = db.get(TrackProposal, _first_track_id(db, room["id"]))
        track.youtube_id = ""
        db.commit()

        assert asyncio.run(lock.resolve_locked_track(db, track)) is None
    finally:
        db.close()


def _first_track_id(db, room_id):
    return db.scalar(
        select(TrackProposal.id).where(TrackProposal.room_id == room_id)
    )
