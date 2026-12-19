from tests.conftest import auth_headers, second_user_headers


def test_create_and_get_playlist(client, auth_headers):
    created = client.post(
        "/playlists/", json={"name": "Chill", "description": "Relax"}, headers=auth_headers
    )
    assert created.status_code == 201
    playlist_id = created.json()["id"]

    fetched = client.get(f"/playlists/{playlist_id}", headers=auth_headers)
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Chill"


def test_list_playlists_is_scoped_to_owner(client, auth_headers, second_user_headers):
    for name in ("A", "B"):
        client.post("/playlists/", json={"name": name}, headers=auth_headers)
    client.post("/playlists/", json={"name": "Other"}, headers=second_user_headers)

    response = client.get("/playlists/", headers=auth_headers)
    assert response.status_code == 200
    assert [p["name"] for p in response.json()] == ["A", "B"]

    other = client.get("/playlists/", headers=second_user_headers).json()
    assert [p["name"] for p in other] == ["Other"]


def test_other_user_cannot_read_or_delete_playlist(client, auth_headers, second_user_headers):
    playlist_id = client.post(
        "/playlists/", json={"name": "Private"}, headers=auth_headers
    ).json()["id"]

    assert client.get(f"/playlists/{playlist_id}", headers=second_user_headers).status_code == 404
    assert client.delete(f"/playlists/{playlist_id}", headers=second_user_headers).status_code == 404
    assert client.delete(f"/playlists/{playlist_id}", headers=auth_headers).status_code == 200


def test_get_missing_playlist_returns_404(client, auth_headers):
    response = client.get("/playlists/9999", headers=auth_headers)
    assert response.status_code == 404


def test_delete_playlist(client, auth_headers):
    created = client.post(
        "/playlists/", json={"name": "ToDelete"}, headers=auth_headers
    ).json()
    response = client.delete(f"/playlists/{created['id']}", headers=auth_headers)
    assert response.status_code == 200
    assert client.get(f"/playlists/{created['id']}", headers=auth_headers).status_code == 404


def test_add_and_list_tracks(client, auth_headers):
    playlist_id = client.post(
        "/playlists/", json={"name": "Mix"}, headers=auth_headers
    ).json()["id"]

    track = client.post(
        f"/playlists/{playlist_id}/tracks",
        json={"title": "Daylight", "artist": "David Kushner", "youtube_id": "MoN9ql6Yymw"},
        headers=auth_headers,
    )
    assert track.status_code == 201
    client.post(
        f"/playlists/{playlist_id}/tracks",
        json={"title": "Escapism", "artist": "RAYE", "youtube_id": "nCvjZCPzLJ8"},
        headers=auth_headers,
    )

    tracks = client.get(f"/playlists/{playlist_id}/tracks", headers=auth_headers)
    assert tracks.status_code == 200
    assert [t["title"] for t in tracks.json()] == ["Daylight", "Escapism"]


def test_add_duplicate_track_returns_409(client, auth_headers):
    playlist_id = client.post(
        "/playlists/", json={"name": "Dup"}, headers=auth_headers
    ).json()["id"]
    payload = {"title": "Blinding Lights", "artist": "The Weeknd", "youtube_id": "4NRXx6U8ABQ"}
    assert client.post(
        f"/playlists/{playlist_id}/tracks", json=payload, headers=auth_headers
    ).status_code == 201
    assert client.post(
        f"/playlists/{playlist_id}/tracks", json=payload, headers=auth_headers
    ).status_code == 409


def test_room_track_is_not_reused_by_playlist(client, auth_headers):
    from tests.conftest import create_room

    room = create_room(client, auth_headers)
    client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Room song", "artist": "A", "youtube_id": "ROOM123"},
        headers=auth_headers,
    )
    playlist_id = client.post(
        "/playlists/", json={"name": "Own"}, headers=auth_headers
    ).json()["id"]

    added = client.post(
        f"/playlists/{playlist_id}/tracks",
        json={"title": "Catalogue song", "artist": "B", "youtube_id": "ROOM123"},
        headers=auth_headers,
    )
    assert added.status_code == 201
    assert added.json()["title"] == "Catalogue song"


def test_cors_header_present_for_origin(client, auth_headers):
    created = client.post(
        "/playlists/",
        json={"name": "Cors"},
        headers={**auth_headers, "Origin": "http://localhost:3000"},
    )
    assert created.status_code == 201
    assert created.headers.get("access-control-allow-origin")


def test_remove_track_keeps_positions_contiguous(client, auth_headers):
    playlist_id = client.post(
        "/playlists/", json={"name": "Order"}, headers=auth_headers
    ).json()["id"]
    ids = []
    for i, yid in enumerate(("AAA", "BBB", "CCC")):
        track = client.post(
            f"/playlists/{playlist_id}/tracks",
            json={"title": f"T{i}", "artist": "X", "youtube_id": yid},
            headers=auth_headers,
        ).json()
        ids.append(track["id"])

    response = client.delete(
        f"/playlists/{playlist_id}/tracks/{ids[1]}", headers=auth_headers
    )
    assert response.status_code == 200

    tracks = client.get(f"/playlists/{playlist_id}/tracks", headers=auth_headers).json()
    assert [t["id"] for t in tracks] == [ids[0], ids[2]]
