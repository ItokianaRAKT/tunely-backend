import json

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.models.user import User
from app.routes import ws as ws_module
from conftest import create_room, create_test_token, decode_test_token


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

        socket.send_text(json.dumps({
            "event": "ADD_TRACK",
            "data": {"title": "One More Time", "artist": "Daft Punk", "videoId": "FGBhQbmPwH8"},
        }))
        queue = receive(socket, "queue_updated")["queue"]
        assert [t["videoId"] for t in queue] == ["FGBhQbmPwH8"]


def test_add_track_errors_are_sent_to_the_sender(client, auth_headers, monkeypatch):
    monkeypatch.setattr(ws_module, "resolve_track_metadata", lambda title, artist: None)
    room = create_room(client, auth_headers)
    with client.websocket_connect(f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]) as socket:
        receive(socket, "ROOM_STATE")
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": {"title": "zzzz", "artist": "nobody"}}))
        error = receive(socket, "ERROR")
        assert (error["action"], error["code"]) == ("ADD_TRACK", "TRACK_NOT_FOUND")

        track = {"title": "One More Time", "artist": "Daft Punk", "videoId": "FGBhQbmPwH8"}
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        receive(socket, "queue_updated")
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        assert receive(socket, "ERROR")["code"] == "DUPLICATE_TRACK"


def test_failing_command_reports_error_and_keeps_socket_open(client, auth_headers):
    room = create_room(client, auth_headers)
    with client.websocket_connect(f"/rooms/{room['code']}/ws", subprotocols=[token_of(auth_headers)]) as socket:
        receive(socket, "ROOM_STATE")
        socket.send_text(json.dumps({"event": "LIKE", "data": ["not", "an", "object"]}))
        error = receive(socket, "ERROR")
        assert (error["action"], error["code"]) == ("LIKE", "SERVER_ERROR")

        track = {"title": "One More Time", "artist": "Daft Punk", "videoId": "FGBhQbmPwH8"}
        socket.send_text(json.dumps({"event": "ADD_TRACK", "data": track}))
        assert len(receive(socket, "queue_updated")["queue"]) == 1
