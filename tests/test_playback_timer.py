import json
import time

import pytest
from conftest import create_room
from test_ws import (
    add_tracks,
    receive,
    send_and_get_state,
    token_of,
    unverified_ws_tokens,  # noqa: F401  (autouse fixture)
)

from app.routes import ws as ws_module


@pytest.fixture(autouse=True)
def no_end_grace(monkeypatch):
    monkeypatch.setattr(ws_module, "END_GRACE_MS", 0)


def play_short_track(socket, ids, video_id, seconds=1):
    send_and_get_state(socket, "HOST_PLAY", {"trackId": ids[video_id]})
    return send_and_get_state(
        socket, "TRACK_DURATION", {"trackId": ids[video_id], "durationSeconds": seconds}
    )


def test_server_starts_the_next_track_when_the_current_one_ends(client, auth_headers):
    code = create_room(client, auth_headers)["code"]
    with client.websocket_connect(
        f"/rooms/{code}/ws", subprotocols=[token_of(auth_headers)]
    ) as host:
        receive(host, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa", "bbbbbbbbbbb")
        state = play_short_track(host, ids, "aaaaaaaaaaa")
        assert state["currentTrack"]["durationSeconds"] == 1
        # Nobody sends anything: the server advances on its own.
        assert receive(host, "SYNC_PLAY")["videoId"] == "bbbbbbbbbbb"
        state = receive(host, "ROOM_STATE")
        assert state["currentTrack"]["videoId"] == "bbbbbbbbbbb"


def test_pause_cancels_the_end_of_track_timer(client, auth_headers):
    code = create_room(client, auth_headers)["code"]
    with client.websocket_connect(
        f"/rooms/{code}/ws", subprotocols=[token_of(auth_headers)]
    ) as host:
        receive(host, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa", "bbbbbbbbbbb")
        play_short_track(host, ids, "aaaaaaaaaaa")
        send_and_get_state(host, "HOST_PAUSE", {"pausedAtPosition": 0.2})
        time.sleep(1.5)
        state = send_and_get_state(host, "UPDATE_ROOM_SETTINGS", {"mode": "REMOTE"})
        assert state["currentTrack"]["videoId"] == "aaaaaaaaaaa"
        assert state["isPlaying"] is False


def test_only_the_playing_device_reports_the_duration(client, auth_headers, second_user_headers):
    code = create_room(client, auth_headers)["code"]
    client.post(f"/rooms/{code}/join", headers=second_user_headers)
    path = f"/rooms/{code}/ws"
    with (
        client.websocket_connect(path, subprotocols=[token_of(auth_headers)]) as host,
        client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as guest,
    ):
        receive(host, "ROOM_STATE")
        receive(guest, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa")
        send_and_get_state(host, "HOST_PLAY", {"trackId": ids["aaaaaaaaaaa"]})
        guest.send_text(
            json.dumps(
                {
                    "event": "TRACK_DURATION",
                    "data": {"trackId": ids["aaaaaaaaaaa"], "durationSeconds": 2},
                }
            )
        )
        state = send_and_get_state(host, "UPDATE_ROOM_SETTINGS", {"mode": "REMOTE"})
        assert state["currentTrack"]["durationSeconds"] == 0


def test_a_late_skip_for_an_ended_track_is_ignored(client, auth_headers):
    code = create_room(client, auth_headers)["code"]
    with client.websocket_connect(
        f"/rooms/{code}/ws", subprotocols=[token_of(auth_headers)]
    ) as host:
        receive(host, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")
        send_and_get_state(host, "HOST_PLAY", {"trackId": ids["aaaaaaaaaaa"]})
        state = send_and_get_state(host, "HOST_SKIP", {"trackId": ids["aaaaaaaaaaa"]})
        playing = state["currentTrack"]["videoId"]
        host.send_text(json.dumps({"event": "HOST_SKIP", "data": {"trackId": ids["aaaaaaaaaaa"]}}))
        state = send_and_get_state(host, "UPDATE_ROOM_SETTINGS", {"mode": "REMOTE"})
        assert state["currentTrack"]["videoId"] == playing
