from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "wl@example.com", "wlhost")
    host_headers = auth_headers(client, "wl@example.com")
    room = client.post("/rooms/", json={"name": "WS"}, headers=host_headers).json()

    register_user(client, "wg@example.com", "wlguest")
    guest_headers = auth_headers(client, "wg@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    host_token = host_headers["Authorization"].split()[-1]
    guest_token = guest_headers["Authorization"].split()[-1]
    return room["code"], host_headers, guest_headers, host_token, guest_token


def test_socket_disconnect_does_not_announce_participant_left(client):
    """Closing a socket must not imply the participant left the room."""
    code, host_headers, _, host_token, guest_token = setup_room(client)

    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        assert host_ws.receive_json()["event"] == "participant_joined"

        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}"):
            assert host_ws.receive_json()["event"] == "participant_joined"

        # The guest closes their socket (leaving the `with` block).
        # The next event the host receives must be the track proposal below:
        # a spurious `participant_left` would fail the assertion.
        proposed = client.post(
            f"/rooms/{code}/tracks",
            json={"title": "T", "artist": "A", "youtube_id": "WSLEFT1"},
            headers=host_headers,
        )
        assert proposed.status_code == 201

        event = host_ws.receive_json()
        assert event["event"] == "track_added"

    # The guest is still a member of the room.
    detail = client.get(f"/rooms/{code}", headers=host_headers)
    names = {p["username"] for p in detail.json()["participants"]}
    assert names == {"wlhost", "wlguest"}


def test_explicit_leave_still_announces_participant_left(client):
    """The REST leave endpoint keeps broadcasting participant_left."""
    code, _, guest_headers, _, _ = setup_room(client)

    with client.websocket_connect(
        f"/rooms/{code}/ws?token={guest_headers['Authorization'].split()[-1]}"
    ) as guest_ws:
        assert guest_ws.receive_json()["event"] == "participant_joined"

        left = client.post(f"/rooms/{code}/leave", headers=guest_headers)
        assert left.status_code == 200

        event = guest_ws.receive_json()
        assert event["event"] == "participant_left"
        assert event["data"]["username"] == "wlguest"
