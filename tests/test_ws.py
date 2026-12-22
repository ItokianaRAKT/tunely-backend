import json

import pytest
from conftest import create_room, create_test_token, decode_test_token
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.models.user import User
from app.routes import ws as ws_module


@pytest.fixture(autouse=True)
def unverified_ws_tokens(monkeypatch):
    # Test tokens are signed with a local key, not Clerk's JWKS.
    def resolve(token, db):
        try:
            sub = decode_test_token(token)["sub"]
        except Exception:
            return None
        return db.scalar(select(User).where(User.clerk_user_id == sub))

    monkeypatch.setattr(ws_module, "get_user_from_token", resolve)


def token_of(headers):
    return headers["Authorization"].split()[1]


def receive(socket, event):
    while True:
        message = json.loads(socket.receive_text())
        if message["event"] == event:
            return message["data"]


def close_code(client, path, subprotocols):
    with client.websocket_connect(path, subprotocols=subprotocols) as socket:
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_text()
    return closed.value.code


def test_invalid_token_closes_with_4001(client, auth_headers):
    room = create_room(client, auth_headers)
    assert close_code(client, f"/rooms/{room['code']}/ws", ["not-a-jwt"]) == 4001


def test_unknown_room_closes_with_4004(client, auth_headers):
    assert close_code(client, "/rooms/NOPE00/ws", [token_of(auth_headers)]) == 4004


def test_non_member_closes_with_4003(client, auth_headers, second_user_headers):
    room = create_room(client, auth_headers)
    assert close_code(client, f"/rooms/{room['code']}/ws", [token_of(second_user_headers)]) == 4003


def test_host_sees_self_and_can_add_track(client, auth_headers):
    room = create_room(client, auth_headers)
    token = token_of(auth_headers)
    with client.websocket_connect(f"/rooms/{room['code']}/ws", subprotocols=[token]) as socket:
        assert socket.accepted_subprotocol == token
        state = receive(socket, "ROOM_STATE")
        assert [p["userId"] for p in state["participants"]] == ["user_test123"]

        socket.send_text(
            json.dumps(
                {
                    "event": "ADD_TRACK",
                    "data": {
                        "title": "One More Time",
                        "artist": "Daft Punk",
                        "videoId": "FGBhQbmPwH8",
                    },
                }
            )
        )
        queue = receive(socket, "queue_updated")["queue"]
        assert [t["videoId"] for t in queue] == ["FGBhQbmPwH8"]


def test_add_track_errors_are_sent_to_the_sender(client, auth_headers, monkeypatch):
    monkeypatch.setattr(ws_module, "resolve_track_metadata", lambda title, artist: None)
    room = create_room(client, auth_headers)
    with client.websocket_connect(
        f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]
    ) as socket:
        receive(socket, "ROOM_STATE")
        socket.send_text(
            json.dumps({"event": "ADD_TRACK", "data": {"title": "zzzz", "artist": "nobody"}})
        )
        error = receive(socket, "ERROR")
        assert (error["action"], error["code"]) == ("ADD_TRACK", "TRACK_NOT_FOUND")

        track = {"title": "One More Time", "artist": "Daft Punk", "videoId": "FGBhQbmPwH8"}
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        receive(socket, "queue_updated")
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        assert receive(socket, "ERROR")["code"] == "DUPLICATE_TRACK"


def test_failing_command_reports_error_and_keeps_socket_open(client, auth_headers):
    room = create_room(client, auth_headers)
    with client.websocket_connect(
        f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]
    ) as socket:
        receive(socket, "ROOM_STATE")
        socket.send_text(json.dumps({"event": "LIKE", "data": ["not", "an", "object"]}))
        error = receive(socket, "ERROR")
        assert (error["action"], error["code"]) == ("LIKE", "SERVER_ERROR")

        track = {"title": "One More Time", "artist": "Daft Punk", "videoId": "FGBhQbmPwH8"}
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        assert len(receive(socket, "queue_updated")["queue"]) == 1


def add_tracks(socket, *video_ids):
    """Queue tracks and return their ids by video id."""
    for video_id in video_ids:
        socket.send_text(
            json.dumps(
                {
                    "event": "ADD_TRACK",
                    "data": {"title": f"Song {video_id}", "artist": "Artist", "videoId": video_id},
                }
            )
        )
        state = receive(socket, "ROOM_STATE")
    return {t["videoId"]: t["id"] for t in state["queue"]}


def send_and_get_state(socket, event, data=None):
    socket.send_text(json.dumps({"event": event, "data": data or {}}))
    return receive(socket, "ROOM_STATE")


def video_ids(state):
    return [t["videoId"] for t in state["queue"]]


def test_queue_follows_votes_and_skips_pick_the_top_track(client, auth_headers):
    room = create_room(client, auth_headers)
    with client.websocket_connect(
        f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]
    ) as socket:
        receive(socket, "ROOM_STATE")
        ids = add_tracks(socket, "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")

        send_and_get_state(socket, "LIKE", {"trackId": ids["ccccccccccc"]})
        state = send_and_get_state(socket, "DISLIKE", {"trackId": ids["aaaaaaaaaaa"]})
        assert video_ids(state) == ["ccccccccccc", "bbbbbbbbbbb", "aaaaaaaaaaa"]

        state = send_and_get_state(socket, "HOST_SKIP")
        assert state["currentTrack"]["videoId"] == "ccccccccccc"
        assert video_ids(state) == ["ccccccccccc", "bbbbbbbbbbb", "aaaaaaaaaaa"]

        # A vote on a waiting track reorders it without moving the playing one.
        # Switching a's dislike to a like takes it from -1 to +1, ahead of b.
        state = send_and_get_state(socket, "LIKE", {"trackId": ids["aaaaaaaaaaa"]})
        assert video_ids(state) == ["ccccccccccc", "aaaaaaaaaaa", "bbbbbbbbbbb"]

        state = send_and_get_state(socket, "HOST_SKIP")
        # The played track leaves the queue; the best waiting one plays next.
        assert state["currentTrack"]["videoId"] == "aaaaaaaaaaa"
        assert video_ids(state) == ["aaaaaaaaaaa", "bbbbbbbbbbb"]


def test_idle_socket_releases_its_database_connection(client, auth_headers):
    from app.database import engine

    room = create_room(client, auth_headers)
    with client.websocket_connect(
        f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]
    ) as socket:
        receive(socket, "ROOM_STATE")
        assert engine.pool.checkedout() == 0
        send_and_get_state(socket, "HOST_PAUSE", {"pausedAtPosition": 3})
        assert engine.pool.checkedout() == 0


def test_new_host_controls_the_room_after_a_transfer(client, auth_headers, second_user_headers):
    room = create_room(client, auth_headers)
    code = room["code"]
    client.post(f"/rooms/{code}/join", headers=second_user_headers)
    with client.websocket_connect(
        f"/rooms/{code}/ws", subprotocols=[token_of(second_user_headers)]
    ) as guest:
        receive(guest, "ROOM_STATE")
        response = client.post(
            f"/rooms/{code}/transfer", json={"username": "seconduser"}, headers=auth_headers
        )
        assert response.status_code == 200, response.text
        receive(guest, "ROOM_STATE")

        guest.send_text(json.dumps({"event": "HOST_PAUSE", "data": {"pausedAtPosition": 12}}))
        # A trailing command that always answers, so a refused pause fails instead of hanging.
        guest.send_text(
            json.dumps(
                {
                    "event": "ADD_TRACK",
                    "data": {"title": "x", "artist": "y", "videoId": "zzzzzzzzzzz"},
                }
            )
        )
        assert "SYNC_PAUSE" in events_until(guest, "track_added")


def events_until(socket, last_event):
    events = []
    while not events or events[-1] != last_event:
        events.append(json.loads(socket.receive_text())["event"])
    return events


def events_until_marker(socket):
    """Events received before the sender-only ERROR answering a blank ADD_TRACK."""
    socket.send_text(json.dumps({"event": "ADD_TRACK", "data": {"title": ""}}))
    return events_until(socket, "ERROR")


def test_same_account_on_two_devices_keeps_both_updated(client, auth_headers):
    room = create_room(client, auth_headers)
    path = f"/rooms/{room['code']}/ws"
    token = token_of(auth_headers)
    with client.websocket_connect(path, subprotocols=[token]) as laptop:
        receive(laptop, "ROOM_STATE")
        with client.websocket_connect(path, subprotocols=[token]) as phone:
            receive(phone, "ROOM_STATE")
            add_tracks(phone, "aaaaaaaaaaa")
            assert "track_added" in events_until_marker(laptop)
        # Closing the phone must not announce the user as gone to the laptop.
        assert "participant_left" not in events_until_marker(laptop)


def test_kick_closes_every_device_of_the_participant(client, auth_headers, second_user_headers):
    room = create_room(client, auth_headers)
    code = room["code"]
    client.post(f"/rooms/{code}/join", headers=second_user_headers)
    path = f"/rooms/{code}/ws"
    with (
        client.websocket_connect(path, subprotocols=[token_of(auth_headers)]) as host,
        client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as tab1,
        client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as tab2,
    ):
        receive(host, "ROOM_STATE")
        host.send_text(
            json.dumps({"event": "KICK_PARTICIPANT", "data": {"username": "seconduser"}})
        )
        for tab in (tab1, tab2):
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    tab.receive_text()
            assert closed.value.code == 4403


def test_participants_and_skip_votes_only_count_connected_people(
    client, auth_headers, second_user_headers
):
    room = create_room(client, auth_headers)
    code = room["code"]
    client.post(f"/rooms/{code}/join", headers=second_user_headers)
    path = f"/rooms/{code}/ws"
    with client.websocket_connect(path, subprotocols=[token_of(auth_headers)]) as host:
        receive(host, "ROOM_STATE")
        add_tracks(host, "aaaaaaaaaaa", "bbbbbbbbbbb")
        with client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as guest:
            state = receive(guest, "ROOM_STATE")
            assert sorted(p["username"] for p in state["participants"]) == [
                "seconduser",
                "testuser",
            ]
        receive(host, "participant_left")

        state = send_and_get_state(host, "HOST_PAUSE", {"pausedAtPosition": 0})
        assert [p["username"] for p in state["participants"]] == ["testuser"]

        # Alone in the room, one vote is a majority even though two people joined.
        host.send_text(json.dumps({"event": "VOTE_SKIP", "data": {}}))
        votes = receive(host, "SKIP_VOTES_UPDATE")
        assert (votes["count"], votes["required"]) == (0, 1)
        assert receive(host, "ROOM_STATE")["currentTrack"]["videoId"] == "aaaaaaaaaaa"


def test_skip_votes_reset_when_the_host_plays_another_track(
    client, auth_headers, second_user_headers
):
    from app.database import SessionLocal

    with SessionLocal() as db:
        db.add(User(clerk_user_id="user_test789", username="thirduser", email="third@example.com"))
        db.commit()
    third_headers = {"Authorization": f"Bearer {create_test_token('user_test789', 'thirduser')}"}
    room = create_room(client, auth_headers)
    code = room["code"]
    path = f"/rooms/{code}/ws"
    for headers in (second_user_headers, third_headers):
        client.post(f"/rooms/{code}/join", headers=headers)
    with (
        client.websocket_connect(path, subprotocols=[token_of(auth_headers)]) as host,
        client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as second,
        client.websocket_connect(path, subprotocols=[token_of(third_headers)]) as third,
    ):
        receive(second, "ROOM_STATE")
        receive(third, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")
        send_and_get_state(host, "HOST_PLAY", {"trackId": ids["aaaaaaaaaaa"]})

        second.send_text(json.dumps({"event": "VOTE_SKIP", "data": {}}))
        votes = receive(second, "SKIP_VOTES_UPDATE")
        assert (votes["count"], votes["required"]) == (1, 2)

        send_and_get_state(host, "HOST_PLAY", {"trackId": ids["bbbbbbbbbbb"]})
        third.send_text(json.dumps({"event": "VOTE_SKIP", "data": {}}))
        # Read on `second`: it already consumed the first update, third has not.
        votes = receive(second, "SKIP_VOTES_UPDATE")
        assert (votes["count"], votes["required"]) == (1, 2)


def test_host_play_resumes_at_the_requested_position(client, auth_headers):
    room = create_room(client, auth_headers)
    with client.websocket_connect(
        f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]
    ) as host:
        receive(host, "ROOM_STATE")
        ids = add_tracks(host, "aaaaaaaaaaa")
        host.send_text(
            json.dumps(
                {
                    "event": "HOST_PLAY",
                    "data": {"trackId": ids["aaaaaaaaaaa"], "pausedAtPosition": 60},
                }
            )
        )
        sync = receive(host, "SYNC_PLAY")
        # Clients compute the position as (now - startAt): it must already be 60 s.
        assert abs((sync["serverTime"] - sync["startAt"]) / 1000 - 60) < 1


def test_kicked_proposer_cannot_reconnect(client, auth_headers, second_user_headers):
    code = create_room(client, auth_headers)["code"]
    client.post(f"/rooms/{code}/join", headers=second_user_headers)
    path = f"/rooms/{code}/ws"
    with client.websocket_connect(path, subprotocols=[token_of(auth_headers)]) as host:
        receive(host, "ROOM_STATE")
        with client.websocket_connect(path, subprotocols=[token_of(second_user_headers)]) as guest:
            receive(guest, "ROOM_STATE")
            add_tracks(guest, "bbbbbbbbbbb")
            host.send_text(
                json.dumps({"event": "KICK_PARTICIPANT", "data": {"username": "seconduser"}})
            )
            receive(host, "participant_kicked")
    # A page reload must not bring them back through the track they proposed.
    assert close_code(client, path, [token_of(second_user_headers)]) == 4003


def test_resolved_track_keeps_the_itunes_title(client, auth_headers, monkeypatch):
    monkeypatch.setattr(
        ws_module,
        "resolve_track_metadata",
        lambda title, artist: {
            "video_id": "4NRXx6U8ABQ",
            "title": "The Weeknd - Blinding Lights (Official Video)",
            "artist": "TheWeekndVEVO",
        },
    )
    code = create_room(client, auth_headers)["code"]
    with client.websocket_connect(
        f"/rooms/{code}/ws", subprotocols=[token_of(auth_headers)]
    ) as host:
        receive(host, "ROOM_STATE")
        host.send_text(
            json.dumps(
                {
                    "event": "ADD_TRACK",
                    "data": {"title": "Blinding Lights", "artist": "The Weeknd"},
                }
            )
        )
        track = receive(host, "track_added")
    assert (track["title"], track["artist"], track["videoId"]) == (
        "Blinding Lights",
        "The Weeknd",
        "4NRXx6U8ABQ",
    )
