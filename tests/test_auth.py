from tests.conftest import auth_headers, register_user


def test_register_creates_user(client):
    response = client.post(
        "/auth/register",
        json={
            "email": "alice@example.com",
            "username": "alice",
            "password": "password123",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "alice"
    assert body["email"] == "alice@example.com"
    assert "hashed_password" not in body


def test_register_rejects_duplicate_email(client):
    register_user(client, "dup@example.com", "dup1")
    response = client.post(
        "/auth/register",
        json={
            "email": "dup@example.com",
            "username": "other",
            "password": "password123",
        },
    )
    assert response.status_code == 409


def test_register_rejects_duplicate_username(client):
    register_user(client, "u@example.com", "shared")
    response = client.post(
        "/auth/register",
        json={
            "email": "other@example.com",
            "username": "shared",
            "password": "password123",
        },
    )
    assert response.status_code == 409


def test_login_returns_token(client):
    register_user(client, "bob@example.com", "bob")
    response = client.post(
        "/auth/login", json={"email": "bob@example.com", "password": "password123"}
    )
    assert response.status_code == 200
    assert response.json()["access_token"]
    assert response.json()["token_type"] == "bearer"


def test_login_rejects_wrong_password(client):
    register_user(client, "bob2@example.com", "bob2")
    response = client.post(
        "/auth/login", json={"email": "bob2@example.com", "password": "wrong"}
    )
    assert response.status_code == 401


def test_me_returns_current_user(client):
    register_user(client, "carol@example.com", "carol")
    headers = auth_headers(client, "carol@example.com")
    response = client.get("/auth/me", headers=headers)
    assert response.status_code == 200
    assert response.json()["username"] == "carol"


def test_me_requires_token(client):
    response = client.get("/auth/me")
    assert response.status_code == 401