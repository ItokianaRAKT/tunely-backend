from tests.conftest import auth_headers, test_user


def test_me_returns_current_user(client, auth_headers, test_user):
    response = client.get("/auth/me", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["username"] == "testuser"


def test_me_requires_token(client):
    response = client.get("/auth/me")
    assert response.status_code == 401
