import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Room, TrackProposal
from app.services import innertube, scheduler
from tests.test_lock import make_room, start_playback


class FakeManager:
    def __init__(self):
        self.calls = []

    async def broadcast(self, code, event, data):
        self.calls.append((code, event, data))


def due_room(client, prefix, tracks, started_seconds_ago=90, duration=100, paused=False):
    room, host, ids = make_room(client, tracks, prefix=prefix)
    start_playback(
        room["id"],
        duration=duration,
        paused=paused,
        started_at=datetime.now(UTC) - timedelta(seconds=started_seconds_ago),
    )
    return room, host, ids


def test_run_lock_cycle_locks_due_room_and_broadcasts(client, monkeypatch):
    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    async def fake_search(title, artist, expected_duration=None):
        return innertube.VideoResult(
            video_id="SCHED01", title=title, channel=artist, duration_seconds=150
        )

    monkeypatch.setattr(innertube, "search_video", fake_search)

    room, _, _ = due_room(client, "sch1", ["SC001", "SC002"])
    # Text-only next track: no id yet, resolved after the lock.
    db = SessionLocal()
    try:
        next_track = [t for t in _tracks(db, room["id"]) if t.id != _current_id(db, room["id"])]
        next_track[0].youtube_id = ""
        db.commit()
        locked_id = next_track[0].id
    finally:
        db.close()

    locked = asyncio.run(scheduler.run_lock_cycle())
    assert locked == 1

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        assert db_room.locked_next_track_id == locked_id
        assert _track_by_id(db, locked_id).youtube_id == "SCHED01"
    finally:
        db.close()

    events = [(code, event) for code, event, _ in fake.calls]
    assert (room["code"], "next_track_locked") in events
    assert (room["code"], "queue_updated") in events

    lock_payload = next(d for c, e, d in fake.calls if e == "next_track_locked")
    assert lock_payload["track_id"] == locked_id
    assert lock_payload["youtube_id"] == "SCHED01"


def test_run_lock_cycle_skips_rooms_that_are_not_due(client, monkeypatch):
    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    early, _, _ = due_room(
        client, "sch2", ["SC011", "SC012"], started_seconds_ago=5
    )
    paused, _, _ = due_room(
        client, "sch3", ["SC021", "SC022"], paused=True
    )
    no_duration, _, _ = due_room(
        client, "sch4", ["SC031", "SC032"], duration=None
    )

    assert asyncio.run(scheduler.run_lock_cycle()) == 0
    assert fake.calls == []

    db = SessionLocal()
    try:
        for room_id in (early["id"], paused["id"], no_duration["id"]):
            assert db.get(Room, room_id).locked_next_track_id is None
    finally:
        db.close()


def test_run_lock_cycle_is_idempotent(client, monkeypatch):
    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    due_room(client, "sch5", ["SC041", "SC042"])

    assert asyncio.run(scheduler.run_lock_cycle()) == 1
    assert asyncio.run(scheduler.run_lock_cycle()) == 0


def test_run_lock_cycle_survives_a_failing_room(client, monkeypatch):
    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    async def boom(*args, **kwargs):
        raise innertube.InnerTubeError("offline")

    monkeypatch.setattr(innertube, "search_video", boom)

    due_room(client, "sch6", ["SC051", "SC052"])

    # InnerTube failures are swallowed by resolve_locked_track: the lock is
    # still applied, the cycle must not raise.
    assert asyncio.run(scheduler.run_lock_cycle()) == 1

    db = SessionLocal()
    try:
        rooms = db.query(Room).all()
        assert any(r.locked_next_track_id is not None for r in rooms)
    finally:
        db.close()


def test_run_lock_cycle_logs_and_continues_on_unexpected_error(client, monkeypatch, caplog):
    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    def broken_lock(db, room):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(scheduler, "lock_next_track", broken_lock)

    due_room(client, "sch7", ["SC061", "SC062"])

    with caplog.at_level("ERROR", logger="tunely.scheduler"):
        assert asyncio.run(scheduler.run_lock_cycle()) == 0

    assert any("lock cycle failed" in record.message for record in caplog.records)


def test_scheduler_disabled_by_env():
    # tests/conftest.py sets ENABLE_LOCK_SCHEDULER=false, and the flag is
    # read at import time, so no background loop ever starts in the suite.
    assert scheduler.ENABLED is False
    assert asyncio.run(scheduler.start_lock_scheduler()) is None


def test_start_and_stop_scheduler_task(monkeypatch):
    monkeypatch.setattr(scheduler, "ENABLED", True)
    monkeypatch.setattr(scheduler, "TICK_SECONDS", 0.01)

    async def run():
        task = await scheduler.start_lock_scheduler()
        assert task is not None
        await scheduler.stop_lock_scheduler(task)
        assert task.cancelled()

    asyncio.run(run())


def _tracks(db, room_id):
    return list(
        db.scalars(select(TrackProposal).where(TrackProposal.room_id == room_id)).all()
    )


def _current_id(db, room_id):
    return db.get(Room, room_id).current_track_id


def _track_by_id(db, track_id):
    return db.get(TrackProposal, track_id)
