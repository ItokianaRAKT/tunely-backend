import pytest

import app.auth as auth_module


def test_get_clerk_user_id_from_token(monkeypatch):
    monkeypatch.setattr(auth_module, "CLERK_JWKS_URL", "https://example.com/.well-known/jwks.json")
    monkeypatch.setattr(auth_module, "CLERK_ISSUER", "https://example.clerk.accounts.dev")
    monkeypatch.setattr(auth_module, "CLERK_AUDIENCE", "ap_123")

    class FakeSigningKey:
        key = "public-key"

    class FakeClient:
        def get_signing_key_from_jwt(self, _token):
            return FakeSigningKey()

    def fake_decode(token, key, **kwargs):
        assert token == "token-123"
        assert key == "public-key"
        assert kwargs["algorithms"] == ["RS256"]
        assert kwargs["issuer"] == "https://example.clerk.accounts.dev"
        assert kwargs["audience"] == "ap_123"
        return {"sub": "user_123"}

    monkeypatch.setattr(auth_module, "_jwk_client", None)
    monkeypatch.setattr(auth_module.jwt, "PyJWKClient", lambda _url: FakeClient())
    monkeypatch.setattr(auth_module.jwt, "decode", fake_decode)

    assert auth_module.get_clerk_user_id_from_token("token-123") == "user_123"


def test_missing_clerk_jwks_url_raises_runtime_error(monkeypatch):
    monkeypatch.setattr(auth_module, "CLERK_JWKS_URL", None)
    with pytest.raises(RuntimeError, match="CLERK_JWKS_URL"):
        auth_module.get_clerk_user_id_from_token("token")
