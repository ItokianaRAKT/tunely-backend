from datetime import UTC, datetime

from app.database import SessionLocal
from app.models import Room, TrackProposal
from app.services import playback
from app.services.player import skip_to_next
from tests.conftest import auth_headers, register_user


def setup_room_with_tracks(client, youtube_ids=("PL11111", "PL22222")):
    register_user(client, "pb@example.com", "pbhost")
    host = auth_headers(client, "pb@example.com")
    room = client.post("/rooms/", json={"name": "PB"}, headers=host).json()

    tracks = []
    for index, youtube_id in enumerate(youtube_ids, start=1):
        track = client.post(
            f"/rooms/{room['code']}/tracks",
            json={"title": f"Song {index}", "artist": "Artist", "youtube_id": youtube_id},
            headers=host,
        ).json()
        tracks.append(track)
    return room, host, tracks


def test_skip_records_playback_start_and_resets_state(client):
    room, host, tracks = setup_room_with_tracks(client)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        db_room.is_paused = True
        db_room.paused_at = datetime.now(UTC)
        db_room.locked_next_track_id = tracks[1]["id"]
        db.commit()

        # The locked track is the one that plays next, so the skip picks it.
        next_track = skip_to_next(db, db_room)
        db.refresh(db_room)

        assert next_track.id == tracks[1]["id"]
        assert db_room.playback_started_at is not None
        assert db_room.is_paused is False
        assert db_room.paused_at is None
        assert db_room.locked_next_track_id is None
        assert db_room.current_track_id == tracks[1]["id"]
    finally:
        db.close()


def test_skip_on_empty_queue_still_restarts_the_clock(client):
    register_user(client, "pb2@example.com", "pb2")
    host = auth_headers(client, "pb2@example.com")
    room = client.post("/rooms/", json={"name": "PB2"}, headers=host).json()

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        assert db_room.playback_started_at is None

        result = skip_to_next(db, db_room)
        db.refresh(db_room)

        assert result is None
        assert db_room.playback_started_at is not None
        assert db_room.current_track_id is None
    finally:
        db.close()


async def _fake_get_video(video_id):
    from app.services.innertube import VideoResult

    return VideoResult(
        video_id=video_id, title="T", channel="C", duration_seconds=213
    )


async def _fake_search(title, artist):
    from app.services.innertube import VideoResult

    return VideoResult(
        video_id="FOUND01", title=title, channel=artist, duration_seconds=180
    )


def test_load_duration_uses_player_endpoint(monkeypatch):
    from app.services import innertube

    calls = []

    async def fake_get_video(video_id):
        calls.append(video_id)
        return await _fake_get_video(video_id)

    monkeypatch.setattr(innertube, "get_video", fake_get_video)

    db = SessionLocal()
    try:
        proposal = TrackProposal(
            room_id=1,
            proposed_by=1,
            title="T",
            artist="A",
            youtube_id="KNOWNID",
            status="queued",
            vote_count=0,
        )
        db.add(proposal)
        db.flush()

        duration = db_session_run(db, proposal)
        assert duration == 213
        assert calls == ["KNOWNID"]
        assert proposal.duration_seconds == 213
    finally:
        db.close()


def db_session_run(db, proposal):
    import asyncio

    return asyncio.run(playback.load_duration(db, proposal))


def test_load_duration_searches_when_id_missing(monkeypatch):
    from app.services import innertube

    searched = []

    async def fake_search(title, artist):
        searched.append((title, artist))
        return await _fake_search(title, artist)

    monkeypatch.setattr(innertube, "search_video", fake_search)

    db = SessionLocal()
    try:
        proposal = TrackProposal(
            room_id=1,
            proposed_by=1,
            title="Only Text",
            artist="Someone",
            youtube_id="",
            status="queued",
            vote_count=0,
        )
        db.add(proposal)
        db.flush()

        duration = db_session_run(db, proposal)
        assert duration == 180
        assert searched == [("Only Text", "Someone")]
        assert proposal.youtube_id == "FOUND01"
        assert proposal.duration_seconds == 180
    finally:
        db.close()


def test_load_duration_returns_existing_duration_without_calling_innerTube(monkeypatch):
    from app.services import innertube

    def fail(*args, **kwargs):
        raise AssertionError("InnerTube must not be called twice")

    monkeypatch.setattr(innertube, "get_video", fail)
    monkeypatch.setattr(innertube, "search_video", fail)

    db = SessionLocal()
    try:
        proposal = TrackProposal(
            room_id=1,
            proposed_by=1,
            title="T",
            artist="A",
            youtube_id="KNOWNID",
            status="queued",
            vote_count=0,
            duration_seconds=99,
        )
        db.add(proposal)
        db.flush()

        assert db_session_run(db, proposal) == 99
    finally:
        db.close()


def test_load_duration_swallows_inner_tube_errors(monkeypatch):
    from app.services import innertube

    async def boom(*args, **kwargs):
        raise innertube.InnerTubeError("offline")

    monkeypatch.setattr(innertube, "get_video", boom)
    monkeypatch.setattr(innertube, "search_video", boom)

    db = SessionLocal()
    try:
        proposal = TrackProposal(
            room_id=1,
            proposed_by=1,
            title="T",
            artist="A",
            youtube_id="KNOWNID",
            status="queued",
            vote_count=0,
        )
        db.add(proposal)
        db.flush()

        assert db_session_run(db, proposal) is None
        assert proposal.duration_seconds is None
    finally:
        db.close()


def test_skip_endpoint_returns_duration(client, monkeypatch):
    from app.services import innertube

    async def fake_get_video(video_id):
        return await _fake_get_video(video_id)

    monkeypatch.setattr(innertube, "get_video", fake_get_video)

    room, host, tracks = setup_room_with_tracks(client)

    response = client.post(f"/rooms/{room['code']}/current/next", headers=host)
    assert response.status_code == 200
    payload = response.json()
    assert payload["track"]["id"] == tracks[0]["id"]
    assert payload["track"]["duration_seconds"] == 213

    detail = client.get(f"/rooms/{room['code']}/current", headers=host).json()
    assert detail["track"]["id"] == tracks[0]["id"]
