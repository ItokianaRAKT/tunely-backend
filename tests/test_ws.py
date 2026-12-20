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
