from tests.conftest import auth_headers, register_user


def setup_room(client):
    register_user(client, "vp_host@example.com", "vp_host")
    host = auth_headers(client, "vp_host@example.com")
    room = client.post("/rooms/", json={"name": "Votes"}, headers=host).json()

    register_user(client, "vp_guest@example.com", "vp_guest")
    guest = auth_headers(client, "vp_guest@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest)
    return room["code"], host, guest


def propose(client, code, headers, youtube_id="KEEPME"):
    response = client.post(
        f"/rooms/{code}/tracks",
        json={"title": f"Kept {youtube_id}", "artist": "A", "youtube_id": youtube_id},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def queue(client, code, headers):
    return client.get(f"/rooms/{code}/tracks", headers=headers).json()


def test_votes_stay_active_after_guest_leaves(client):
    code, host, guest = setup_room(client)
    track = propose(client, code, host)

    assert client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=guest).status_code == 200
    assert client.post(f"/rooms/{code}/leave", headers=guest).status_code == 200

    assert queue(client, code, host)[0]["vote_count"] == 1


def test_dislikes_stay_active_after_guest_leaves(client):
    code, host, guest = setup_room(client)
    track = propose(client, code, host)

    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)
    client.post(f"/rooms/{code}/leave", headers=guest)

    assert queue(client, code, host)[0]["vote_count"] == -1


def test_track_proposed_by_a_leaving_guest_stays_in_queue(client):
    code, host, guest = setup_room(client)
    track = propose(client, code, guest, youtube_id="GUESTTRK")
    client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=guest)

    client.post(f"/rooms/{code}/leave", headers=guest)

    tracks = queue(client, code, host)
    assert len(tracks) == 1
    assert tracks[0]["vote_count"] == 1


def test_left_guest_cannot_vote_until_they_rejoin(client):
    code, host, guest = setup_room(client)
    track = propose(client, code, host)

    client.post(f"/rooms/{code}/leave", headers=guest)

    liked = client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=guest)
    assert liked.status_code == 403

    assert client.post(f"/rooms/{code}/join", headers=guest).status_code == 201
    assert client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=guest).status_code == 200


def test_rejoining_does_not_allow_a_second_vote(client):
    code, host, guest = setup_room(client)
    track = propose(client, code, host)

    client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=guest)
    client.post(f"/rooms/{code}/leave", headers=guest)
    assert client.post(f"/rooms/{code}/join", headers=guest).status_code == 201

    assert client.post(
        f"/rooms/{code}/tracks/{track['id']}/like", headers=guest
    ).status_code == 409
    assert client.post(
        f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest
    ).status_code == 200
    assert queue(client, code, host)[0]["vote_count"] == -1


def test_rejoining_reuses_the_same_participant(client):
    code, host, guest = setup_room(client)

    before = client.get(f"/rooms/{code}", headers=guest).json()["participants"]
    guest_id = next(p["id"] for p in before if p["username"] == "vp_guest")

    client.post(f"/rooms/{code}/leave", headers=guest)
    assert client.get(f"/rooms/{code}", headers=guest).status_code == 403

    client.post(f"/rooms/{code}/join", headers=guest)
    after = client.get(f"/rooms/{code}", headers=guest).json()["participants"]
    assert [p["id"] for p in after if p["username"] == "vp_guest"] == [guest_id]


def test_rejoined_guest_can_vote_on_other_tracks(client):
    code, host, guest = setup_room(client)
    first = propose(client, code, host, youtube_id="FIRST")
    second = propose(client, code, host, youtube_id="SECOND")

    client.post(f"/rooms/{code}/tracks/{first['id']}/like", headers=guest)
    client.post(f"/rooms/{code}/leave", headers=guest)
    client.post(f"/rooms/{code}/join", headers=guest)

    liked = client.post(f"/rooms/{code}/tracks/{second['id']}/like", headers=guest)
    assert liked.status_code == 200

    tracks = {t["id"]: t["vote_count"] for t in queue(client, code, host)}
    assert tracks[first["id"]] == 1
    assert tracks[second["id"]] == 1
