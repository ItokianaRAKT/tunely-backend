import pytest
from sqlalchemy import update
from starlette.websockets import WebSocketDisconnect

from app.database import SessionLocal
from app.models import User
from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "ia@example.com", "iahost")
    host_headers = auth_headers(client, "ia@example.com")
    room = client.post("/rooms/", json={"name": "WS"}, headers=host_headers).json()
    token = host_headers["Authorization"].split()[-1]
    return room["code"], token


def test_deactivated_user_cannot_open_websocket(client):
    """A deactivated user must be rejected over WS like over REST."""
    code, token = setup_room(client)

    db = SessionLocal()
    try:
        db.execute(update(User).where(User.username == "iahost").values(is_active=False))
        db.commit()
    finally:
        db.close()

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(f"/rooms/{code}/ws?token={token}"):
            pass
    assert exc_info.value.code == 4001


def test_active_user_can_open_websocket(client):
    code, token = setup_room(client)

    with client.websocket_connect(f"/rooms/{code}/ws?token={token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
