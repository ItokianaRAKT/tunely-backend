import asyncio
from datetime import UTC, datetime, timedelta

from app.database import SessionLocal
from app.models import Room
from app.services import lock, playback
from tests.conftest import auth_headers, register_user
from tests.test_lock import make_room, start_playback


def join_guest(client, room_code, prefix):
    register_user(client, f"{prefix}@example.com", prefix)
    guest = auth_headers(client, f"{prefix}@example.com")
    client.post(f"/rooms/{room_code}/join", headers=guest)
    return guest


# --- service -------------------------------------------------------------


def test_pause_freezes_the_clock(client):
    room, _, _ = make_room(client, ["PA001", "PA002"], prefix="svc1")
    start_playback(room["id"], duration=100)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        moment = datetime.now(UTC)
        assert playback.pause_playback(db, db_room, now=moment) is True
        # SQLite stores naive datetimes: normalize before comparing.
        assert lock.as_utc(db_room.paused_at) == moment
        assert db_room.is_paused is True
        # A second pause is refused instead of overwriting paused_at.
        assert playback.pause_playback(db, db_room, now=moment) is False
    finally:
        db.close()


def test_pause_without_playback_is_refused(client):
    room, _, _ = make_room(client, ["PA011"], prefix="svc2")

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        assert playback.pause_playback(db, db_room) is False
        assert db_room.is_paused is False
        assert db_room.paused_at is None
    finally:
        db.close()


def test_resume_shifts_clock_forward_by_pause_duration(client):
    room, _, _ = make_room(client, ["PA021", "PA022"], prefix="svc3")
    start_playback(room["id"], duration=100)

    started = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    paused_at = started + timedelta(seconds=50)
    resumed_at = paused_at + timedelta(seconds=30)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        db_room.playback_started_at = started
        db.commit()

        assert playback.pause_playback(db, db_room, now=paused_at) is True
        assert playback.resume_playback(db, db_room, now=resumed_at) is True

        # 30s of pause pushes the clock 30s forward: only the 50s actually
        # listened to count as elapsed playback.
        assert lock.as_utc(db_room.playback_started_at) == started + timedelta(
            seconds=30
        )
        assert db_room.is_paused is False
        assert db_room.paused_at is None
    finally:
        db.close()


def test_resume_without_pause_is_refused(client):
    room, _, _ = make_room(client, ["PA031", "PA032"], prefix="svc4")
    start_playback(room["id"], duration=100)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        before = db_room.playback_started_at
        assert playback.resume_playback(db, db_room) is False
        assert db_room.playback_started_at == before
        assert db_room.is_paused is False
    finally:
        db.close()


def test_lock_deadline_survives_pause_and_resume(client):
    room, _, _ = make_room(client, ["PA041", "PA042"], prefix="svc5")
    start_playback(room["id"], duration=100)

    started = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    paused_at = started + timedelta(seconds=50)
    resumed_at = paused_at + timedelta(seconds=30)

    db = SessionLocal()
    try:
        db_room = db.get(Room, room["id"])
        db_room.playback_started_at = started
        db.commit()

        # While paused the clock is frozen: no lock can come due.
        playback.pause_playback(db, db_room, now=paused_at)
        assert lock.lock_deadline(db, db_room) is None
        assert lock.is_lock_due(db, db_room, now=resumed_at) is False

        playback.resume_playback(db, db_room, now=resumed_at)
        # Clock reads started + 30s, so the deadline (clock + 80s) falls 30s
        # after the resume: exactly the 50s of music left minus the 20s lead.
        assert lock.lock_deadline(db, db_room) == resumed_at + timedelta(seconds=30)
        assert lock.is_lock_due(db, db_room, now=resumed_at) is False
        assert (
            lock.is_lock_due(db, db_room, now=resumed_at + timedelta(seconds=31))
            is True
        )
    finally:
        db.close()


# --- REST ----------------------------------------------------------------


def test_host_can_pause_and_resume(client):
    room, host, _ = make_room(client, ["PA051", "PA052"], prefix="rest1")
    start_playback(room["id"], duration=100)
    code = room["code"]

    paused = client.post(f"/rooms/{code}/current/pause", headers=host)
    assert paused.status_code == 200
    assert paused.json()["is_paused"] is True

    detail = client.get(f"/rooms/{code}", headers=host).json()
    assert detail["is_paused"] is True

    current = client.get(f"/rooms/{code}/current", headers=host).json()
    assert current["is_paused"] is True
    assert current["started_at"] is not None

    resumed = client.post(f"/rooms/{code}/current/resume", headers=host)
    assert resumed.status_code == 200
    assert resumed.json()["is_paused"] is False

    detail = client.get(f"/rooms/{code}", headers=host).json()
    assert detail["is_paused"] is False
    current = client.get(f"/rooms/{code}/current", headers=host).json()
    assert current["is_paused"] is False


def test_guest_cannot_pause_or_resume(client):
    room, host, _ = make_room(client, ["PA061", "PA062"], prefix="rest2")
    start_playback(room["id"], duration=100)
    code = room["code"]
    guest = join_guest(client, code, "paguest")

    assert (
        client.post(f"/rooms/{code}/current/pause", headers=guest).status_code == 403
    )

    client.post(f"/rooms/{code}/current/pause", headers=host)
    assert (
        client.post(f"/rooms/{code}/current/resume", headers=guest).status_code == 403
    )


def test_pause_twice_returns_409(client):
    room, host, _ = make_room(client, ["PA071", "PA072"], prefix="rest3")
    start_playback(room["id"], duration=100)
    code = room["code"]

    assert client.post(f"/rooms/{code}/current/pause", headers=host).status_code == 200
    second = client.post(f"/rooms/{code}/current/pause", headers=host)
    assert second.status_code == 409
    assert second.json()["detail"] == "Playback is already paused"


def test_pause_without_playback_returns_409(client):
    room, host, _ = make_room(client, ["PA081"], prefix="rest4")

    response = client.post(f"/rooms/{room['code']}/current/pause", headers=host)
    assert response.status_code == 409
    assert response.json()["detail"] == "Nothing is playing"


def test_resume_without_pause_returns_409(client):
    room, host, _ = make_room(client, ["PA091", "PA092"], prefix="rest5")
    start_playback(room["id"], duration=100)

    response = client.post(f"/rooms/{room['code']}/current/resume", headers=host)
    assert response.status_code == 409
    assert response.json()["detail"] == "Playback is not paused"


def test_rest_pause_and_resume_broadcast_events(client):
    from tests.test_ws_broadcast import setup_room

    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        client.post(
            f"/rooms/{code}/tracks",
            json={"title": "Song", "artist": "A", "youtube_id": "PAUSE01"},
            headers=host_headers,
        )
        assert ws.receive_json()["event"] == "track_added"
        client.post(f"/rooms/{code}/current/next", headers=host_headers)
        assert ws.receive_json()["event"] == "current_track_changed"

        assert (
            client.post(f"/rooms/{code}/current/pause", headers=host_headers).status_code
            == 200
        )
        paused = ws.receive_json()
        assert paused["event"] == "playback_paused"
        assert paused["data"]["is_paused"] is True

        assert (
            client.post(
                f"/rooms/{code}/current/resume", headers=host_headers
            ).status_code
            == 200
        )
        resumed = ws.receive_json()
        assert resumed["event"] == "playback_resumed"
        assert resumed["data"]["is_paused"] is False


# --- WebSocket -----------------------------------------------------------


def test_ws_pause_and_resume_events_are_host_only(client):
    from tests.test_ws_broadcast import setup_room

    code, host_headers, guest_headers, host_token, guest_token = setup_room(
        client
    )
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        with client.websocket_connect(
            f"/rooms/{code}/ws?token={guest_token}"
        ) as guest_ws:
            assert host_ws.receive_json()["event"] == "participant_joined"
            assert guest_ws.receive_json()["event"] == "participant_joined"
            # The host also sees the guest joining.
            assert host_ws.receive_json()["event"] == "participant_joined"

            client.post(
                f"/rooms/{code}/tracks",
                json={"title": "Song", "artist": "A", "youtube_id": "PAUSE02"},
                headers=host_headers,
            )
            assert host_ws.receive_json()["event"] == "track_added"
            assert guest_ws.receive_json()["event"] == "track_added"
            client.post(f"/rooms/{code}/current/next", headers=host_headers)
            assert host_ws.receive_json()["event"] == "current_track_changed"
            assert guest_ws.receive_json()["event"] == "current_track_changed"

            # A guest sending pause is silently ignored: no state change,
            # and the host can still pause right after (a guest pause would
            # have made this one fail as "already paused").
            guest_ws.send_json({"event": "pause", "data": {}})

            host_ws.send_json({"event": "pause", "data": {}})
            event = host_ws.receive_json()
            assert event["event"] == "playback_paused"
            assert guest_ws.receive_json()["event"] == "playback_paused"
            assert client.get(f"/rooms/{code}/current", headers=host_headers).json()[
                "is_paused"
            ] is True

            host_ws.send_json({"event": "resume", "data": {}})
            event = host_ws.receive_json()
            assert event["event"] == "playback_resumed"
            assert guest_ws.receive_json()["event"] == "playback_resumed"
            assert client.get(f"/rooms/{code}/current", headers=host_headers).json()[
                "is_paused"
            ] is False


def test_paused_room_is_not_locked_by_the_scheduler(client, monkeypatch):
    from app.services import scheduler

    class FakeManager:
        def __init__(self):
            self.calls = []

        async def broadcast(self, code, event, data):
            self.calls.append((code, event))

    fake = FakeManager()
    monkeypatch.setattr(scheduler, "manager", fake)

    room, _, _ = make_room(client, ["PA101", "PA102"], prefix="sched1")
    start_playback(
        room["id"],
        duration=100,
        started_at=datetime.now(UTC) - timedelta(seconds=90),
        paused=True,
    )

    assert asyncio.run(scheduler.run_lock_cycle()) == 0
    assert fake.calls == []

    db = SessionLocal()
    try:
        assert db.get(Room, room["id"]).locked_next_track_id is None
    finally:
        db.close()
