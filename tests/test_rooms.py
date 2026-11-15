from tests.conftest import auth_headers, register_user


def create_room(client, headers, name="Room"):
    response = client.post("/rooms/", json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_room_makes_host_participant(client):
    register_user(client, "host@example.com", "host")
    headers = auth_headers(client, "host@example.com")

    room = create_room(client, headers)
    assert room["code"]
    assert room["is_active"] is True

    detail = client.get(f"/rooms/{room['code']}", headers=headers)
    assert detail.status_code == 200
    participants = detail.json()["participants"]
    assert len(participants) == 1
    assert participants[0]["username"] == "host"
    assert participants[0]["role"] == "host"


def test_join_and_get_room(client):
    register_user(client, "h@example.com", "h")
    host_headers = auth_headers(client, "h@example.com")
    room = create_room(client, host_headers)

    register_user(client, "g@example.com", "g")
    guest_headers = auth_headers(client, "g@example.com")

    joined = client.post(f"/rooms/{room['code']}/join", headers=guest_headers)
    assert joined.status_code == 201
    assert joined.json()["role"] == "guest"

    detail = client.get(f"/rooms/{room['code']}", headers=guest_headers).json()
    assert {p["username"] for p in detail["participants"]} == {"h", "g"}


def test_join_unknown_room_returns_404(client):
    register_user(client, "j@example.com", "j")
    headers = auth_headers(client, "j@example.com")
    assert client.post("/rooms/NOPE9/join", headers=headers).status_code == 404


def test_join_twice_returns_409(client):
    register_user(client, "h2@example.com", "h2")
    host_headers = auth_headers(client, "h2@example.com")
    room = create_room(client, host_headers)

    register_user(client, "g2@example.com", "g2")
    guest_headers = auth_headers(client, "g2@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)
    assert client.post(f"/rooms/{room['code']}/join", headers=guest_headers).status_code == 409


def test_propose_and_duplicate_track(client):
    register_user(client, "h3@example.com", "h3")
    headers = auth_headers(client, "h3@example.com")
    room = create_room(client, headers)

    payload = {"title": "Escapism", "artist": "RAYE", "youtube_id": "nCvjZCPzLJ8"}
    assert client.post(f"/rooms/{room['code']}/tracks", json=payload, headers=headers).status_code == 201
    assert client.post(f"/rooms/{room['code']}/tracks", json=payload, headers=headers).status_code == 409

    tracks = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert len(tracks) == 1
    assert tracks[0]["vote_count"] == 0


def test_propose_without_youtube_id(client):
    register_user(client, "h5@example.com", "h5")
    headers = auth_headers(client, "h5@example.com")
    room = create_room(client, headers)

    payload = {"title": "Daylight", "artist": "David Kushner"}
    response = client.post(f"/rooms/{room['code']}/tracks", json=payload, headers=headers)
    assert response.status_code == 201
    assert response.json()["youtube_id"] == ""

    # A different song without an ID is not a duplicate.
    other = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Escapism", "artist": "RAYE"},
        headers=headers,
    )
    assert other.status_code == 201


def test_propose_stores_official_duration(client):
    register_user(client, "dur@example.com", "dur")
    headers = auth_headers(client, "dur@example.com")
    room = create_room(client, headers)

    payload = {
        "title": "Get Lucky",
        "artist": "Daft Punk",
        "duration_seconds": 369,
    }
    response = client.post(
        f"/rooms/{room['code']}/tracks", json=payload, headers=headers
    )
    assert response.status_code == 201
    assert response.json()["duration_seconds"] == 369

    tracks = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert tracks[0]["duration_seconds"] == 369


def test_propose_without_duration_stays_valid(client):
    register_user(client, "nodur@example.com", "nodur")
    headers = auth_headers(client, "nodur@example.com")
    room = create_room(client, headers)

    response = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Daylight", "artist": "David Kushner"},
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json()["duration_seconds"] is None


def test_propose_title_only(client):
    register_user(client, "h6@example.com", "h6")
    headers = auth_headers(client, "h6@example.com")
    room = create_room(client, headers)

    response = client.post(
        f"/rooms/{room['code']}/tracks", json={"title": "Intro"}, headers=headers
    )
    assert response.status_code == 201
    assert response.json()["artist"] == ""


def test_propose_duplicate_by_title_and_artist(client):
    register_user(client, "h7@example.com", "h7")
    headers = auth_headers(client, "h7@example.com")
    room = create_room(client, headers)

    assert (
        client.post(
            f"/rooms/{room['code']}/tracks",
            json={"title": "Daylight", "artist": "David Kushner"},
            headers=headers,
        ).status_code
        == 201
    )
    # Same song, different casing, still no YouTube ID.
    duplicate = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "DAYLIGHT", "artist": "david kushner"},
        headers=headers,
    )
    assert duplicate.status_code == 409

    # Title-only proposal of a song already queued with its artist.
    title_only = client.post(
        f"/rooms/{room['code']}/tracks", json={"title": "Daylight"}, headers=headers
    )
    assert title_only.status_code == 409

    tracks = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert len(tracks) == 1


def test_propose_requires_membership(client):
    register_user(client, "h4@example.com", "h4")
    headers = auth_headers(client, "h4@example.com")
    room = create_room(client, headers)

    register_user(client, "outsider@example.com", "outsider")
    outsider = auth_headers(client, "outsider@example.com")
    response = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "ZZZZZZ"},
        headers=outsider,
    )
    assert response.status_code == 403


def test_like_unlike_and_queue_order(client):
    register_user(client, "h5@example.com", "h5")
    headers = auth_headers(client, "h5@example.com")
    room = create_room(client, headers)

    t1 = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "One", "artist": "A", "youtube_id": "111111"},
        headers=headers,
    ).json()
    t2 = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Two", "artist": "B", "youtube_id": "222222"},
        headers=headers,
    ).json()

    first = client.post(f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=headers)
    assert first.status_code == 200
    assert first.json()["vote_count"] == 1

    assert client.post(
        f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=headers
    ).status_code == 409

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert queue[0]["id"] == t1["id"]
    assert queue[0]["vote_count"] == 1

    unliked = client.delete(f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=headers)
    assert unliked.status_code == 200

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert queue[0]["id"] == t1["id"]
    assert queue[0]["vote_count"] == 0

    liked_two = client.post(f"/rooms/{room['code']}/tracks/{t2['id']}/like", headers=headers)
    assert liked_two.status_code == 200

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=headers).json()
    assert queue[0]["id"] == t2["id"]


def test_remove_current_playing_track_returns_400(client):
    register_user(client, "cp1@example.com", "cp1")
    headers = auth_headers(client, "cp1@example.com")
    room = create_room(client, headers)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Now", "artist": "A", "youtube_id": "991001"},
        headers=headers,
    ).json()

    started = client.post(f"/rooms/{room['code']}/current/next", headers=headers)
    assert started.status_code == 200

    removed = client.delete(f"/rooms/{room['code']}/tracks/{track['id']}", headers=headers)
    assert removed.status_code == 400
    assert "playing" in removed.json()["detail"].lower()

    current = client.get(f"/rooms/{room['code']}/current", headers=headers).json()
    assert current["track"]["id"] == track["id"]


def test_remove_track_restrictions(client):
    register_user(client, "r1@example.com", "r1")
    headers = auth_headers(client, "r1@example.com")
    room = create_room(client, headers)

    register_user(client, "r2@example.com", "r2")
    other = auth_headers(client, "r2@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=other)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "333333"},
        headers=headers,
    ).json()

    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=other
    ).status_code == 403

    client.post(f"/rooms/{room['code']}/tracks/{track['id']}/like", headers=headers)
    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=headers
    ).status_code == 400

    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=other
    ).status_code == 403


def setup_removal_room(client, users):
    register_user(client, f"{users[0]}@example.com", users[0])
    headers = auth_headers(client, f"{users[0]}@example.com")
    room = create_room(client, headers)

    all_headers = [headers]
    for name in users[1:]:
        register_user(client, f"{name}@example.com", name)
        extra = auth_headers(client, f"{name}@example.com")
        client.post(f"/rooms/{room['code']}/join", headers=extra)
        all_headers.append(extra)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "666666"},
        headers=all_headers[0],
    ).json()
    return room["code"], all_headers, track


def test_remove_track_allowed_with_only_dislikes(client):
    code, headers, track = setup_removal_room(client, ["dr1", "dr2"])

    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=headers[0])
    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=headers[1])

    queue = client.get(f"/rooms/{code}/tracks", headers=headers[0]).json()
    assert queue[0]["vote_count"] == -2

    removed = client.delete(f"/rooms/{code}/tracks/{track['id']}", headers=headers[0])
    assert removed.status_code == 200


def test_remove_track_blocked_when_score_is_zero_but_like_exists(client):
    code, headers, track = setup_removal_room(client, ["dr3", "dr4"])

    client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=headers[0])
    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=headers[1])

    queue = client.get(f"/rooms/{code}/tracks", headers=headers[0]).json()
    assert queue[0]["vote_count"] == 0

    assert client.delete(
        f"/rooms/{code}/tracks/{track['id']}", headers=headers[0]
    ).status_code == 400


def test_remove_track_blocked_when_score_is_negative_but_like_exists(client):
    code, headers, track = setup_removal_room(client, ["dr5", "dr6", "dr7"])

    client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=headers[0])
    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=headers[1])
    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=headers[2])

    queue = client.get(f"/rooms/{code}/tracks", headers=headers[0]).json()
    assert queue[0]["vote_count"] == -1

    assert client.delete(
        f"/rooms/{code}/tracks/{track['id']}", headers=headers[0]
    ).status_code == 400


def test_skip_to_next_and_current_track(client):
    register_user(client, "s1@example.com", "s1")
    host_headers = auth_headers(client, "s1@example.com")
    room = create_room(client, host_headers)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Play", "artist": "A", "youtube_id": "444444"},
        headers=host_headers,
    ).json()

    assert client.get(f"/rooms/{room['code']}/current", headers=host_headers).json()["track"] is None

    skipped = client.post(f"/rooms/{room['code']}/current/next", headers=host_headers)
    assert skipped.status_code == 200
    assert skipped.json()["track"]["id"] == track["id"]

    current = client.get(f"/rooms/{room['code']}/current", headers=host_headers).json()
    assert current["track"]["id"] == track["id"]


def test_guest_cannot_skip(client):
    register_user(client, "h6@example.com", "h6")
    host_headers = auth_headers(client, "h6@example.com")
    room = create_room(client, host_headers)

    register_user(client, "g6@example.com", "g6")
    guest_headers = auth_headers(client, "g6@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    assert client.post(
        f"/rooms/{room['code']}/current/next", headers=guest_headers
    ).status_code == 403


def test_skip_empty_queue_clears_current(client):
    register_user(client, "h7@example.com", "h7")
    host_headers = auth_headers(client, "h7@example.com")
    room = create_room(client, host_headers)

    response = client.post(f"/rooms/{room['code']}/current/next", headers=host_headers)
    assert response.status_code == 200
    assert response.json()["track"] is None


def test_delete_room_only_for_host(client):
    register_user(client, "h8@example.com", "h8")
    host_headers = auth_headers(client, "h8@example.com")
    room = create_room(client, host_headers)

    register_user(client, "g8@example.com", "g8")
    guest_headers = auth_headers(client, "g8@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest_headers)

    assert client.delete(f"/rooms/{room['code']}", headers=guest_headers).status_code == 403
    assert client.delete(f"/rooms/{room['code']}", headers=host_headers).status_code == 200
    assert client.get(f"/rooms/{room['code']}", headers=host_headers).status_code == 404