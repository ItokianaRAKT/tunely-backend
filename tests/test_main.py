def test_unexpected_errors_keep_cors_headers(client, auth_headers, monkeypatch):
    from app.routes import rooms

    def boom(db):
        raise RuntimeError("boom")

    monkeypatch.setattr(rooms, "get_unique_code", boom)
    response = client.post(
        "/rooms/",
        json={"name": "x"},
        headers={**auth_headers, "Origin": "http://localhost:5173"},
    )
    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
