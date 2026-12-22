def test_me_returns_current_user(client, auth_headers, test_user):
    response = client.get("/auth/me", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["username"] == "testuser"


def test_me_requires_token(client):
    response = client.get("/auth/me")
    assert response.status_code == 401


def test_accounts_created_close_together_get_distinct_users(monkeypatch):
    from app import deps
    from app.database import SessionLocal

    # Real Clerk ids created minutes apart share their first characters.
    monkeypatch.setattr(deps, "get_clerk_token_payload", lambda token: {"sub": token})
    db = SessionLocal()
    try:
        first = deps.resolve_user_from_token("user_3NormSC8mbjDOtQ48PX8xspK7HH", db)
        second = deps.resolve_user_from_token("user_3NormX69j75l8BSy4FUHSqB6Wov", db)
        assert first.username != second.username
        assert deps.resolve_user_from_token("user_3NormX69j75l8BSy4FUHSqB6Wov", db) is not None
    finally:
        db.close()
