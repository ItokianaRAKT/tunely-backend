"""Host privileges: seek, remove (except the current song), skip, kick."""

import time

import pytest
from starlette.websockets import WebSocketDisconnect

from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "hp_host@example.com", "hp_host")
    host_headers = auth_headers(client, "hp_host@example.com")
    room = client.post("/rooms/", json={"name": "Privileges"}, headers=host_headers).json()

    register_user(client, "hp_guest@example.com", "hp_guest")
    guest_headers = auth_headers(client, "hp_guest@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    host_token = host_headers["Authorization"].split()[-1]
    guest_token = guest_headers["Authorization"].split()[-1]
    return room["code"], host_token, guest_token


def enter(ws):
    """Consume the connect-time participant_joined + ROOM_STATE pair."""
    joined = ws.receive_json()
    state = ws.receive_json()
    assert joined["event"] == "participant_joined"
    assert state["event"] == "ROOM_STATE"
    return state["data"]


def add_track(ws, title, video_id):
    ws.send_json({
        "event": "ADD_TRACK",
        "data": {
            "title": title,
            "artist": "Artist",
            "videoId": video_id,
            "durationSeconds": 120,
        },
    })
    events = [ws.receive_json(), ws.receive_json()]
    sync = next(event for event in events if event["event"] == "QUEUE_SYNC")
    track = next(t for t in sync["data"]["queue"] if t["title"] == title)
    return track["id"]


def probe_pause(ws, position):
    """Pause at a known position and return the resulting ROOM_STATE.

    Refused actions broadcast nothing, so any unexpected event would show
    up first and fail the assertions below.
    """
    ws.send_json({"event": "HOST_PAUSE", "data": {"pausedAtPosition": position}})
    first = ws.receive_json()
    second = ws.receive_json()
    assert first["event"] == "SYNC_PAUSE", f"unexpected event {first['event']}"
    assert first["data"]["pausedAtPosition"] == position
    assert second["event"] == "ROOM_STATE"
    return second["data"]


def test_host_can_seek_and_guest_cannot(client):
    code, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            enter(guest_ws)
            assert host_ws.receive_json()["event"] == "participant_joined"

            host_ws.send_json({"event": "HOST_SEEK", "data": {"position": 42}})
            first = host_ws.receive_json()
            assert first["event"] == "SYNC_PAUSE"
            assert first["data"]["pausedAtPosition"] == 42
            assert host_ws.receive_json()["event"] == "ROOM_STATE"

            guest_ws.send_json({"event": "HOST_SEEK", "data": {"position": 99}})
            state = probe_pause(host_ws, 7)
            # A guest seek is refused: the only pause broadcast is the probe.
            assert state["pausedAtPosition"] == 7


def test_host_seek_repositions_a_playing_track(client):
    code, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        track_id = add_track(host_ws, "Seek me", "vid_seek")
        host_ws.send_json(
            {"event": "HOST_PLAY", "data": {"trackId": track_id, "videoId": "vid_seek"}}
        )
        assert host_ws.receive_json()["event"] == "SYNC_PLAY"
        assert host_ws.receive_json()["event"] == "ROOM_STATE"

        host_ws.send_json({"event": "HOST_SEEK", "data": {"position": 42}})
        first = host_ws.receive_json()
        assert first["event"] == "SYNC_PLAY"
        assert first["data"]["startAt"] <= int(time.time() * 1000) - 41_000
        assert host_ws.receive_json()["event"] == "ROOM_STATE"


def test_host_can_remove_a_track_with_positive_votes(client):
    code, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        first_id = add_track(host_ws, "First", "vid_first")
        second_id = add_track(host_ws, "Second", "vid_second")

        host_ws.send_json(
            {"event": "TOGGLE_VOTE", "data": {"trackId": first_id, "value": 1}}
        )
        events = [host_ws.receive_json(), host_ws.receive_json()]
        assert any(event["event"] == "QUEUE_SYNC" for event in events)

        host_ws.send_json({"event": "REMOVE_TRACK", "data": {"trackId": first_id}})
        events = [host_ws.receive_json(), host_ws.receive_json()]
        sync = next(event for event in events if event["event"] == "QUEUE_SYNC")
        ids = [t["id"] for t in sync["data"]["queue"]]
        assert first_id not in ids
        assert second_id in ids


def test_the_current_track_cannot_be_removed(client):
    code, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            enter(guest_ws)
            assert host_ws.receive_json()["event"] == "participant_joined"

            first_id = add_track(host_ws, "Current", "vid_current")
            second_id = add_track(host_ws, "Next", "vid_next")
            host_ws.send_json(
                {"event": "HOST_PLAY", "data": {"trackId": first_id, "videoId": "vid_current"}}
            )
            assert host_ws.receive_json()["event"] == "SYNC_PLAY"
            assert host_ws.receive_json()["event"] == "ROOM_STATE"

            # Host refuses to erase the song currently playing.
            host_ws.send_json({"event": "REMOVE_TRACK", "data": {"trackId": first_id}})
            state = probe_pause(host_ws, 7)
            assert state["currentTrack"] is not None
            assert state["currentTrack"]["id"] == first_id
            assert first_id in [t["id"] for t in state["queue"]]

            # Guests cannot remove anything either.
            guest_ws.send_json({"event": "REMOVE_TRACK", "data": {"trackId": second_id}})
            state = probe_pause(host_ws, 9)
            assert second_id in [t["id"] for t in state["queue"]]


def test_host_can_skip_to_the_next_track(client):
    code, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        first_id = add_track(host_ws, "Skip one", "vid_one")
        second_id = add_track(host_ws, "Skip two", "vid_two")
        host_ws.send_json(
            {"event": "HOST_PLAY", "data": {"trackId": first_id, "videoId": "vid_one"}}
        )
        assert host_ws.receive_json()["event"] == "SYNC_PLAY"
        state = host_ws.receive_json()
        assert state["event"] == "ROOM_STATE"
        assert state["data"]["currentTrack"]["id"] == first_id

        host_ws.send_json({"event": "HOST_SKIP", "data": {}})
        first = host_ws.receive_json()
        assert first["event"] == "SYNC_PLAY"
        assert first["data"]["videoId"] == "vid_two"
        state = host_ws.receive_json()
        assert state["event"] == "ROOM_STATE"
        assert state["data"]["currentTrack"]["id"] == second_id
        assert state["data"]["isPlaying"] is True


def test_host_can_kick_a_guest(client):
    code, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            enter(guest_ws)
            assert host_ws.receive_json()["event"] == "participant_joined"

            host_ws.send_json(
                {"event": "KICK_PARTICIPANT", "data": {"username": "hp_guest"}}
            )
            first = host_ws.receive_json()
            assert first["event"] == "participant_kicked"
            assert first["data"]["username"] == "hp_guest"
            state = host_ws.receive_json()
            assert state["event"] == "ROOM_STATE"
            assert [p["username"] for p in state["data"]["participants"]] == ["hp_host"]

            with pytest.raises(WebSocketDisconnect):
                while True:
                    guest_ws.receive_json()


def test_guests_cannot_use_host_actions(client):
    code, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            enter(guest_ws)
            assert host_ws.receive_json()["event"] == "participant_joined"
            track_id = add_track(host_ws, "Guarded", "vid_guarded")

            guest_ws.send_json(
                {"event": "HOST_PAUSE", "data": {"pausedAtPosition": 5}}
            )
            state = probe_pause(host_ws, 7)
            assert state["pausedAtPosition"] == 7

            guest_ws.send_json({"event": "HOST_SEEK", "data": {"position": 99}})
            probe_pause(host_ws, 8)

            guest_ws.send_json({"event": "HOST_SKIP", "data": {}})
            state = probe_pause(host_ws, 9)
            assert state["currentTrack"] is None

            guest_ws.send_json({"event": "REMOVE_TRACK", "data": {"trackId": track_id}})
            state = probe_pause(host_ws, 10)
            assert track_id in [t["id"] for t in state["queue"]]

            guest_ws.send_json(
                {"event": "KICK_PARTICIPANT", "data": {"username": "hp_host"}}
            )
            state = probe_pause(host_ws, 11)
            assert len(state["participants"]) == 2


def test_the_host_cannot_be_kicked(client):
    code, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        enter(host_ws)
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            enter(guest_ws)
            assert host_ws.receive_json()["event"] == "participant_joined"

            host_ws.send_json(
                {"event": "KICK_PARTICIPANT", "data": {"username": "hp_host"}}
            )
            state = probe_pause(host_ws, 7)
            assert len(state["participants"]) == 2
            roles = {p["username"]: p["role"] for p in state["participants"]}
            assert roles["hp_host"] == "host"
