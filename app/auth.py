import os
from typing import Any

import jwt
from dotenv import load_dotenv

load_dotenv()

CLERK_ISSUER = os.getenv("CLERK_ISSUER")
CLERK_AUDIENCE = os.getenv("CLERK_AUDIENCE")
# The JWKS endpoint follows the OpenID discovery convention
# ({issuer}/.well-known/jwks.json), so only the issuer is required.
# CLERK_JWKS_URL stays available as an explicit override (self-hosted
# Clerk instances whose JWKS lives elsewhere).
CLERK_JWKS_URL = os.getenv("CLERK_JWKS_URL") or (
    f"{CLERK_ISSUER.rstrip('/')}/.well-known/jwks.json" if CLERK_ISSUER else None
)


_jwk_client: jwt.PyJWKClient | None = None


def get_jwk_client() -> jwt.PyJWKClient:
    global _jwk_client
    if not CLERK_JWKS_URL:
        raise RuntimeError(
            "Clerk JWKS endpoint is not configured: set CLERK_ISSUER "
            "(or CLERK_JWKS_URL for a custom endpoint)"
        )
    if _jwk_client is None:
        _jwk_client = jwt.PyJWKClient(CLERK_JWKS_URL)
    return _jwk_client


def get_clerk_token_payload(token: str) -> dict[str, Any]:
    if not token:
        raise ValueError("Missing bearer token")

    signing_key = get_jwk_client().get_signing_key_from_jwt(token)
    decode_kwargs: dict[str, Any] = {
        "algorithms": ["RS256"],
        "options": {"require": ["sub", "exp"]},
    }
    if CLERK_ISSUER:
        decode_kwargs["issuer"] = CLERK_ISSUER
    if CLERK_AUDIENCE:
        decode_kwargs["audience"] = CLERK_AUDIENCE

    payload: dict[str, Any] = jwt.decode(
        token,
        key=signing_key.key,
        **decode_kwargs,
    )
    return payload


def get_clerk_user_id_from_token(token: str) -> str:
    payload = get_clerk_token_payload(token)
    clerk_user_id = payload.get("sub")
    if not clerk_user_id:
        raise ValueError("Token payload is missing the `sub` claim")
    return str(clerk_user_id)
