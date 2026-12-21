from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "thost@example.com", "thost")
    host_headers = auth_headers(client, "thost@example.com")
    room = client.post("/rooms/", json={"name": "WS"}, headers=host_headers).json()

    register_user(client, "tguest@example.com", "tguest")
    guest_headers = auth_headers(client, "tguest@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    host_token = host_headers["Authorization"].split()[-1]
    guest_token = guest_headers["Authorization"].split()[-1]
    return room["code"], host_headers, guest_headers, host_token, guest_token


def propose(client, code, headers, youtube_id="VIDEOID", title="Sky call"):
    return client.post(
        f"/rooms/{code}/tracks",
        json={"title": title, "artist": "Artist", "youtube_id": youtube_id},
        headers=headers,
    )


def test_rest_propose_broadcasts_track_added(client):
    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        response = propose(client, code, host_headers)
        assert response.status_code == 201
        event = ws.receive_json()
        assert event["event"] == "track_added"
        assert event["data"]["title"] == "Sky call"


def test_ws_propose_without_youtube_id_broadcasts_track_added(client):
    code, _, _, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        assert host_ws.receive_json()["event"] == "participant_joined"
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            assert guest_ws.receive_json()["event"] == "participant_joined"
            assert host_ws.receive_json()["event"] == "participant_joined"

            guest_ws.send_json({
                "event": "propose_track",
                "data": {"title": "Sky call", "artist": "Artist"},
            })

            event = host_ws.receive_json()
            assert event["event"] == "track_added"
            assert event["data"]["title"] == "Sky call"
            assert event["data"]["youtube_id"] == ""


def test_rest_like_broadcasts_vote_changed_and_queue_updated(client):
    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        track = propose(client, code, host_headers).json()
        assert ws.receive_json()["event"] == "track_added"

        liked = client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=host_headers)
        assert liked.status_code == 200

        events = {ws.receive_json()["event"], ws.receive_json()["event"]}
        assert events == {"vote_changed", "queue_updated"}


def test_rest_unlike_broadcasts_vote_changed(client):
    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        track = propose(client, code, host_headers).json()
        assert ws.receive_json()["event"] == "track_added"

        client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=host_headers)
        predict = {ws.receive_json()["event"], ws.receive_json()["event"]}
        assert predict == {"vote_changed", "queue_updated"}

        client.delete(f"/rooms/{code}/tracks/{track['id']}/like", headers=host_headers)
        events = {ws.receive_json()["event"], ws.receive_json()["event"]}
        assert events == {"vote_changed", "queue_updated"}


def test_rest_skip_broadcasts_current_track(client):
    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        track = propose(client, code, host_headers).json()
        assert ws.receive_json()["event"] == "track_added"

        skipped = client.post(f"/rooms/{code}/current/next", headers=host_headers)
        assert skipped.status_code == 200
        event = ws.receive_json()
        assert event["event"] == "current_track_changed"
        assert event["data"]["id"] == track["id"]


def test_rest_remove_broadcasts_track_removed(client):
    code, host_headers, _, host_token, _ = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        track = propose(client, code, host_headers).json()
        assert ws.receive_json()["event"] == "track_added"

        removed = client.delete(f"/rooms/{code}/tracks/{track['id']}", headers=host_headers)
        assert removed.status_code == 200
        event = ws.receive_json()
        assert event["event"] == "track_removed"
        assert event["data"]["track_id"] == track["id"]


def test_second_websocket_announces_participant_joined(client):
    code, _, _, host_token, guest_token = setup_room(client)
    with client.websocket_connect(f"/rooms/{code}/ws?token={host_token}") as host_ws:
        with client.websocket_connect(f"/rooms/{code}/ws?token={guest_token}") as guest_ws:
            host_event = host_ws.receive_json()
            assert host_event["event"] == "participant_joined"
            guest_event = guest_ws.receive_json()
            assert host_event["event"] == "participant_joined"
            assert guest_event["event"] == "participant_joined"