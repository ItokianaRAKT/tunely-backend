def test_create_and_get_playlist(client):
    created = client.post(
        "/playlists/", json={"name": "Chill", "description": "Relax"}
    )
    assert created.status_code == 201
    playlist_id = created.json()["id"]

    fetched = client.get(f"/playlists/{playlist_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Chill"


def test_list_playlists(client):
    for name in ("A", "B"):
        client.post("/playlists/", json={"name": name})
    response = client.get("/playlists/")
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_get_missing_playlist_returns_404(client):
    response = client.get("/playlists/9999")
    assert response.status_code == 404


def test_delete_playlist(client):
    created = client.post("/playlists/", json={"name": "ToDelete"}).json()
    response = client.delete(f"/playlists/{created['id']}")
    assert response.status_code == 200
    assert client.get(f"/playlists/{created['id']}").status_code == 404


def test_add_and_list_tracks(client):
    playlist_id = client.post("/playlists/", json={"name": "Mix"}).json()["id"]

    track = client.post(
        f"/playlists/{playlist_id}/tracks",
        json={"title": "Daylight", "artist": "David Kushner", "youtube_id": "MoN9ql6Yymw"},
    )
    assert track.status_code == 201
    client.post(
        f"/playlists/{playlist_id}/tracks",
        json={"title": "Escapism", "artist": "RAYE", "youtube_id": "nCvjZCPzLJ8"},
    )

    tracks = client.get(f"/playlists/{playlist_id}/tracks")
    assert tracks.status_code == 200
    assert [t["title"] for t in tracks.json()] == ["Daylight", "Escapism"]


def test_add_duplicate_track_returns_409(client):
    playlist_id = client.post("/playlists/", json={"name": "Dup"}).json()["id"]
    payload = {"title": "Blinding Lights", "artist": "The Weeknd", "youtube_id": "4NRXx6U8ABQ"}
    assert client.post(f"/playlists/{playlist_id}/tracks", json=payload).status_code == 201
    assert client.post(f"/playlists/{playlist_id}/tracks", json=payload).status_code == 409


def test_cors_header_present_for_origin(client):
    created = client.post(
        "/playlists/",
        json={"name": "Cors"},
        headers={"Origin": "http://localhost:3000"},
    )
    assert created.status_code == 201
    assert created.headers.get("access-control-allow-origin")


def test_remove_track_keeps_positions_contiguous(client):
    playlist_id = client.post("/playlists/", json={"name": "Order"}).json()["id"]
    ids = []
    for i, yid in enumerate(("AAA", "BBB", "CCC")):
        track = client.post(
            f"/playlists/{playlist_id}/tracks",
            json={"title": f"T{i}", "artist": "X", "youtube_id": yid},
        ).json()
        ids.append(track["id"])

    response = client.delete(f"/playlists/{playlist_id}/tracks/{ids[1]}")
    assert response.status_code == 200

    tracks = client.get(f"/playlists/{playlist_id}/tracks").json()
    assert [t["id"] for t in tracks] == [ids[0], ids[2]]