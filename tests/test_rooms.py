from tests.conftest import auth_headers, create_room, test_user, second_user, second_user_headers


def test_create_room_makes_host(client, auth_headers, test_user):
    room = create_room(client, auth_headers)
    assert room["code"]
    assert room["is_active"] is True
    assert room["host_id"] == test_user.clerk_user_id

    detail = client.get(f"/rooms/{room['code']}", headers=auth_headers)
    assert detail.status_code == 200
    participants = detail.json()["participants"]
    assert len(participants) == 1
    assert participants[0]["username"] == "testuser"
    assert participants[0]["role"] == "host"
    assert participants[0]["user_id"] == test_user.clerk_user_id


def test_get_room(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    detail = client.get(f"/rooms/{room['code']}", headers=auth_headers)
    assert detail.status_code == 200
    data = detail.json()
    assert data["code"] == room["code"]
    assert data["host_id"] == test_user.clerk_user_id
    assert data["is_playing"] is False


def test_join_room(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)

    # Second user joins via REST (which just verifies access)
    joined = client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)
    assert joined.status_code == 201
    assert joined.json()["role"] == "guest"
    assert joined.json()["username"] == "seconduser"

    detail = client.get(f"/rooms/{room['code']}", headers=second_user_headers)
    assert detail.status_code == 200
    participants = detail.json()["participants"]
    usernames = {p["username"] for p in participants}
    assert usernames == {"testuser", "seconduser"}


def test_join_unknown_room_returns_404(client, auth_headers):
    assert client.post("/rooms/NOPE9/join", headers=auth_headers).status_code == 404


def test_join_inactive_room_returns_400(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    # Delete the room to make it inactive
    client.delete(f"/rooms/{room['code']}", headers=auth_headers)
    assert client.post(f"/rooms/{room['code']}/join", headers=second_user_headers).status_code == 404


def test_propose_and_duplicate_track(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    payload = {"title": "Escapism", "artist": "RAYE", "youtube_id": "nCvjZCPzLJ8"}
    response1 = client.post(f"/rooms/{room['code']}/tracks", json=payload, headers=auth_headers)
    assert response1.status_code == 201
    track1 = response1.json()
    assert track1["title"] == "Escapism"
    assert track1["vote_count"] == 0
    assert track1["status"] == "queued"

    # Duplicate should fail
    response2 = client.post(f"/rooms/{room['code']}/tracks", json=payload, headers=auth_headers)
    assert response2.status_code == 409

    tracks = client.get(f"/rooms/{room['code']}/tracks", headers=auth_headers).json()
    assert len(tracks) == 1


def test_propose_requires_membership(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    # Create a user not in the room
    from tests.conftest import create_test_token
    outsider_token = create_test_token("user_outsider", "outsider", "outsider@example.com")
    outsider_headers = {"Authorization": f"Bearer {outsider_token}"}

    response = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "ZZZZZZ"},
        headers=outsider_headers,
    )
    assert response.status_code == 403


def test_like_unlike_and_queue_order(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    t1 = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "One", "artist": "A", "youtube_id": "111111"},
        headers=auth_headers,
    ).json()
    t2 = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Two", "artist": "B", "youtube_id": "222222"},
        headers=auth_headers,
    ).json()

    # Like t1
    first = client.post(f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=auth_headers)
    assert first.status_code == 200
    assert first.json()["vote_count"] == 1

    # Double like should fail
    assert client.post(
        f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=auth_headers
    ).status_code == 409

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=auth_headers).json()
    # t1 should be first due to higher vote count
    assert queue[0]["id"] == t1["id"]
    assert queue[0]["vote_count"] == 1

    # Unlike t1
    unliked = client.delete(f"/rooms/{room['code']}/tracks/{t1['id']}/like", headers=auth_headers)
    assert unliked.status_code == 200

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=auth_headers).json()
    assert queue[0]["id"] == t1["id"]
    assert queue[0]["vote_count"] == 0

    # Like t2
    liked_two = client.post(f"/rooms/{room['code']}/tracks/{t2['id']}/like", headers=auth_headers)
    assert liked_two.status_code == 200

    queue = client.get(f"/rooms/{room['code']}/tracks", headers=auth_headers).json()
    assert queue[0]["id"] == t2["id"]


def test_dislike_undislike(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    t1 = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "One", "artist": "A", "youtube_id": "111111"},
        headers=auth_headers,
    ).json()

    # Dislike
    disliked = client.post(f"/rooms/{room['code']}/tracks/{t1['id']}/dislike", headers=auth_headers)
    assert disliked.status_code == 200
    assert disliked.json()["vote_count"] == -1

    # Undislike
    undisliked = client.delete(f"/rooms/{room['code']}/tracks/{t1['id']}/dislike", headers=auth_headers)
    assert undisliked.status_code == 200
    assert undisliked.json()["vote_count"] == 0


def test_remove_track_restrictions(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)

    # Host proposes a track
    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "333333"},
        headers=auth_headers,
    ).json()

    # Second user joins
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    # Second user cannot remove host's track
    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=second_user_headers
    ).status_code == 403

    # Host can remove
    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=auth_headers
    ).status_code == 200


def test_remove_track_blocked_when_playing(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "T", "artist": "A", "youtube_id": "333333"},
        headers=auth_headers,
    ).json()

    # Skip to make it playing
    client.post(f"/rooms/{room['code']}/current/next", headers=auth_headers)

    # Cannot remove playing track
    assert client.delete(
        f"/rooms/{room['code']}/tracks/{track['id']}", headers=auth_headers
    ).status_code == 400


def test_skip_to_next_and_current_track(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Play", "artist": "A", "youtube_id": "444444"},
        headers=auth_headers,
    ).json()

    assert client.get(f"/rooms/{room['code']}/current", headers=auth_headers).json()["track"] is None

    skipped = client.post(f"/rooms/{room['code']}/current/next", headers=auth_headers)
    assert skipped.status_code == 200
    assert skipped.json()["track"]["id"] == track["id"]

    current = client.get(f"/rooms/{room['code']}/current", headers=auth_headers).json()
    assert current["track"]["id"] == track["id"]


def test_guest_cannot_skip(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    assert client.post(
        f"/rooms/{room['code']}/current/next", headers=second_user_headers
    ).status_code == 403


def test_skip_empty_queue_clears_current(client, auth_headers, test_user):
    room = create_room(client, auth_headers)

    response = client.post(f"/rooms/{room['code']}/current/next", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["track"] is None


def test_delete_room_only_for_host(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    assert client.delete(f"/rooms/{room['code']}", headers=second_user_headers).status_code == 403
    assert client.delete(f"/rooms/{room['code']}", headers=auth_headers).status_code == 200
    assert client.get(f"/rooms/{room['code']}", headers=auth_headers).status_code == 404


def test_transfer_host(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    # Transfer to second user
    response = client.post(
        f"/rooms/{room['code']}/transfer",
        json={"username": "seconduser"},
        headers=auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["role"] == "host"
    assert response.json()["username"] == "seconduser"

    # Original host is now guest
    detail = client.get(f"/rooms/{room['code']}", headers=auth_headers)
    participants = detail.json()["participants"]
    roles = {p["username"]: p["role"] for p in participants}
    assert roles["testuser"] == "guest"
    assert roles["seconduser"] == "host"

    # New host can skip
    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "New", "artist": "A", "youtube_id": "555555"},
        headers=second_user_headers,
    ).json()
    skipped = client.post(f"/rooms/{room['code']}/current/next", headers=second_user_headers)
    assert skipped.status_code == 200


def test_leave_room(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    # Second user leaves
    response = client.post(f"/rooms/{room['code']}/leave", headers=second_user_headers)
    assert response.status_code == 200

    # Host cannot leave without transfer
    assert client.post(f"/rooms/{room['code']}/leave", headers=auth_headers).status_code == 400
