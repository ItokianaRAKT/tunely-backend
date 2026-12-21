from tests.conftest import auth_headers, register_user


def setup_room(client, with_guest=True):
    register_user(client, "ht@example.com", "ht")
    host = auth_headers(client, "ht@example.com")
    room = client.post("/rooms/", json={"name": "Host"}, headers=host).json()

    guest = None
    if with_guest:
        register_user(client, "hg@example.com", "hg")
        guest = auth_headers(client, "hg@example.com")
        client.post(f"/rooms/{room['code']}/join", headers=guest)

    return room["code"], host, guest


def roles(client, code, headers):
    detail = client.get(f"/rooms/{code}", headers=headers).json()
    return {p["username"]: p["role"] for p in detail["participants"]}


def test_transfer_host_role_to_guest(client):
    code, host, guest = setup_room(client)

    response = client.post(
        f"/rooms/{code}/transfer", json={"username": "hg"}, headers=host
    )
    assert response.status_code == 200
    assert response.json()["username"] == "hg"
    assert response.json()["role"] == "host"

    assert roles(client, code, guest) == {"ht": "guest", "hg": "host"}


def test_only_host_can_transfer_role(client):
    code, _, guest = setup_room(client)

    response = client.post(
        f"/rooms/{code}/transfer", json={"username": "ht"}, headers=guest
    )
    assert response.status_code == 403


def test_transfer_to_unknown_participant_returns_404(client):
    code, host, _ = setup_room(client)

    response = client.post(
        f"/rooms/{code}/transfer", json={"username": "ghost"}, headers=host
    )
    assert response.status_code == 404


def test_transfer_to_self_returns_400(client):
    code, host, _ = setup_room(client)

    response = client.post(
        f"/rooms/{code}/transfer", json={"username": "ht"}, headers=host
    )
    assert response.status_code == 400


def test_new_host_can_delete_room_old_host_cannot(client):
    code, host, guest = setup_room(client)
    client.post(f"/rooms/{code}/transfer", json={"username": "hg"}, headers=host)

    assert client.delete(f"/rooms/{code}", headers=host).status_code == 403
    assert client.delete(f"/rooms/{code}", headers=guest).status_code == 200


def test_guest_can_leave_room(client):
    code, host, guest = setup_room(client)

    response = client.post(f"/rooms/{code}/leave", headers=guest)
    assert response.status_code == 200

    assert client.get(f"/rooms/{code}", headers=guest).status_code == 403
    assert roles(client, code, host) == {"ht": "host"}


def test_host_cannot_leave_before_transfer(client):
    code, host, guest = setup_room(client)

    response = client.post(f"/rooms/{code}/leave", headers=host)
    assert response.status_code == 400

    assert client.get(f"/rooms/{code}", headers=host).status_code == 200
    assert roles(client, code, guest) == {"ht": "host", "hg": "guest"}


def test_lone_host_cannot_leave_room(client):
    code, host, _ = setup_room(client, with_guest=False)

    assert client.post(f"/rooms/{code}/leave", headers=host).status_code == 400
    assert client.get(f"/rooms/{code}", headers=host).status_code == 200


def test_host_can_leave_after_transfer(client):
    code, host, guest = setup_room(client)
    client.post(f"/rooms/{code}/transfer", json={"username": "hg"}, headers=host)

    response = client.post(f"/rooms/{code}/leave", headers=host)
    assert response.status_code == 200

    assert roles(client, code, guest) == {"hg": "host"}


def test_transfer_broadcasts_host_transferred(client):
    code, host, guest = setup_room(client)
    token = host["Authorization"].split()[-1]

    with client.websocket_connect(f"/rooms/{code}/ws?token={token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        client.post(f"/rooms/{code}/transfer", json={"username": "hg"}, headers=host)
        event = ws.receive_json()
        assert event["event"] == "host_transferred"
        assert event["data"]["username"] == "hg"
        assert event["data"]["role"] == "host"


def test_de_hosted_user_loses_ws_skip(client):
    """The WS session must not keep acting on the role it saw at connect."""
    code, host, guest = setup_room(client)
    token = host["Authorization"].split()[-1]

    track = client.post(
        f"/rooms/{code}/tracks",
        json={"title": "Song", "artist": "A", "youtube_id": "STALE01"},
        headers=host,
    ).json()
    client.post(f"/rooms/{code}/current/next", headers=host)
    # A second track stays queued: votes are only accepted on queued tracks,
    # so this is the one the marker like can target.
    queued = client.post(
        f"/rooms/{code}/tracks",
        json={"title": "Queued", "artist": "A", "youtube_id": "STALE02"},
        headers=host,
    ).json()

    with client.websocket_connect(f"/rooms/{code}/ws?token={token}") as ws:
        assert ws.receive_json()["event"] == "participant_joined"
        # The socket cached the participant row while they were still host.
        client.post(f"/rooms/{code}/transfer", json={"username": "hg"}, headers=host)
        assert ws.receive_json()["event"] == "host_transferred"

        # Skip is dispatched first, then the like: events arrive in order, so
        # a stale host role would surface as current_track_changed ahead of
        # vote_changed.
        ws.send_json({"event": "skip", "data": {}})
        ws.send_json({"event": "like", "data": {"track_id": queued["id"]}})

        first = ws.receive_json()["event"]
        assert first == "vote_changed"

    current = client.get(f"/rooms/{code}/current", headers=host).json()
    assert current["track"] is not None
    assert current["track"]["id"] == track["id"]
