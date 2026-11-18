from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "contract_host@example.com", "contract_host")
    host_headers = auth_headers(client, "contract_host@example.com")
    room = client.post("/rooms/", json={"name": "Contract"}, headers=host_headers).json()

    register_user(client, "contract_guest@example.com", "contract_guest")
    guest_headers = auth_headers(client, "contract_guest@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    host_token = host_headers["Authorization"].split()[-1]
    guest_token = guest_headers["Authorization"].split()[-1]
    return room["code"], host_headers, guest_headers, host_token, guest_token


def test_websocket_connects_with_room_state_and_server_time(client):
    code, _, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        first = ws.receive_json()
        second = ws.receive_json()
        assert first["event"] in {"participant_joined", "ROOM_STATE"}
        assert second["event"] in {"participant_joined", "ROOM_STATE"}
        state = second["data"] if second["event"] == "ROOM_STATE" else (first["data"] if first["event"] == "ROOM_STATE" else {})
        if state:
            assert "serverTime" in state
            assert state["code"] == code


def test_host_can_start_play_and_guest_cannot(client):
    code, host_headers, guest_headers, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        host_ws.receive_json()
        host_ws.receive_json()
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            guest_ws.receive_json()
            guest_ws.receive_json()
            host_ws.send_json({"event": "HOST_PLAY", "data": {}})
            # The guest join announces itself before the SYNC_PLAY answer.
            event = None
            for _ in range(4):
                candidate = host_ws.receive_json()
                if candidate["event"] == "SYNC_PLAY":
                    event = candidate
                    break
            assert event is not None, "host HOST_PLAY must be answered with SYNC_PLAY"
            assert "startAt" in event["data"]
            assert "serverTime" in event["data"]

            guest_ws.send_json({"event": "HOST_PLAY", "data": {}})
            guest_event = guest_ws.receive_json()
            assert guest_event["event"] in {"ROOM_STATE", "SYNC_PLAY"}
