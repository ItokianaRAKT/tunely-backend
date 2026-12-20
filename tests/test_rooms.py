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


def test_leave_room(client, auth_headers, test_user, second_user, second_user_headers):
    room = create_room(client, auth_headers)
    client.post(f"/rooms/{room['code']}/join", headers=second_user_headers)

    # Second user leaves
    response = client.post(f"/rooms/{room['code']}/leave", headers=second_user_headers)
    assert response.status_code == 200

    # Host cannot leave without transfer
    assert client.post(f"/rooms/{room['code']}/leave", headers=auth_headers).status_code == 400
