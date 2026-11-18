import os
from typing import Any

import jwt
from dotenv import load_dotenv

load_dotenv()

CLERK_JWKS_URL = os.getenv("CLERK_JWKS_URL")
CLERK_ISSUER = os.getenv("CLERK_ISSUER")
CLERK_AUDIENCE = os.getenv("CLERK_AUDIENCE")

# Compatibility names for legacy imports that still expect JWT constants.
SECRET_KEY = CLERK_JWKS_URL or "clerk-jwks"
ALGORITHM = "RS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24


def get_clerk_token_payload(token: str) -> dict[str, Any]:
    if not token:
        raise ValueError("Missing bearer token")
    if not CLERK_JWKS_URL:
        raise RuntimeError("CLERK_JWKS_URL is not configured")

    signing_key = jwt.PyJWKClient(CLERK_JWKS_URL).get_signing_key_from_jwt(token)
    decode_kwargs: dict[str, Any] = {"algorithms": ["RS256"]}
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