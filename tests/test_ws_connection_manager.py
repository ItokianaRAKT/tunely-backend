import asyncio
from unittest.mock import AsyncMock

from app.routes.ws import ConnectionManager
from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "cm@example.com", "cmhost")
    host_headers = auth_headers(client, "cm@example.com")
    room = client.post("/rooms/", json={"name": "WS"}, headers=host_headers).json()

    register_user(client, "cm2@example.com", "cmguest")
    guest_headers = auth_headers(client, "cm2@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    host_token = host_headers["Authorization"].split()[-1]
    guest_token = guest_headers["Authorization"].split()[-1]
    return room["code"], host_headers, host_token, guest_token


def test_closing_first_socket_keeps_second_socket_registered(client):
    """A stale socket must not unregister the newer one for the same user."""
    code, host_headers, host_token, guest_token = setup_room(client)

    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        assert host_ws.receive_json()["event"] == "participant_joined"

        # Same guest connects twice (e.g. a reopened tab), then the first
        # socket closes.
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}"):
            assert host_ws.receive_json()["event"] == "participant_joined"
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}"):
            assert host_ws.receive_json()["event"] == "participant_joined"

            # The newer socket must still receive room events.
            proposed = client.post(
                f"/rooms/{code}/tracks",
                json={"title": "T", "artist": "A", "youtube_id": "CMERGE1"},
                headers=host_headers,
            )
            assert proposed.status_code == 201
            assert host_ws.receive_json()["event"] == "track_added"


async def _broadcast_purges_dead_connections():
    manager = ConnectionManager()
    alive = AsyncMock()
    dead = AsyncMock()
    dead.send_text.side_effect = RuntimeError("connection closed")

    manager.active_connections["ROOM"] = {"alive": alive, "dead": dead}

    await manager.broadcast("ROOM", "queue_updated", {"tracks": []})

    assert manager.active_connections["ROOM"] == {"alive": alive}
    alive.send_text.assert_awaited_once()


async def _broadcast_drops_empty_room_entry():
    manager = ConnectionManager()
    dead = AsyncMock()
    dead.send_text.side_effect = RuntimeError("connection closed")
    manager.active_connections["ROOM"] = {"dead": dead}

    await manager.broadcast("ROOM", "queue_updated", {"tracks": []})

    assert "ROOM" not in manager.active_connections


async def _disconnect_keeps_replacement_socket():
    manager = ConnectionManager()
    old = AsyncMock()
    new = AsyncMock()
    manager.active_connections["ROOM"] = {"alice": new}

    # The stale socket closes after being replaced: the newer one stays.
    manager.disconnect("ROOM", "alice", websocket=old)
    assert manager.active_connections["ROOM"] == {"alice": new}

    manager.disconnect("ROOM", "alice", websocket=new)
    assert "ROOM" not in manager.active_connections


def test_broadcast_purges_dead_connections():
    asyncio.run(_broadcast_purges_dead_connections())


def test_broadcast_drops_empty_room_entry():
    asyncio.run(_broadcast_drops_empty_room_entry())


def test_disconnect_keeps_replacement_socket():
    asyncio.run(_disconnect_keeps_replacement_socket())
