import os
import sys
import tempfile
import jwt
import time
from functools import lru_cache

TEST_DB_PATH = os.path.join(tempfile.gettempdir(), "tunely_test.db")
if os.path.exists(TEST_DB_PATH):
    os.remove(TEST_DB_PATH)
os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{TEST_DB_PATH}"
os.environ["CLERK_ISSUER"] = "https://test.clerk.dev"
os.environ["CLERK_AUDIENCE"] = "test-audience"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine, get_db
from app.main import app
from app.models import (  # noqa: F401
    Playlist,
    PlaylistTrack,
    Room,
    Track,
    User,
    Vote,
)
from app.deps import get_current_user


# Valid test RSA private key (PKCS#8 format)
TEST_PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQDbpqi8ZPjaFY9H
q8y4crvUTsimAKZla3M65eHz1fYRz1FSc8ZGIDFZUKVSCGzVwtvtqFPwHSrBN7uL
4iU3b4ZXxRNjJPc5Fw9auKXiOrYVoB3Yr+8suZ1HHMnWh/xWadmbK3RSYHtJl6xD
z2kBOP/SBa0jdI75SdWaJO9KVVmgjfegeFdioNWI+HL0tU0ib0K/aTBepaq5O57l
ysjLcHcfTIbGnKjXysWCIOH758Uow6GrM26yv0DDsU6xg1To4rxvn+4hkjwax7X5
WbG7itc+MK/Sop5EoiermNRPWPMi9TVohbEQUd/SU2SZKmr8QYYpBRXCsCYMPwGi
eqKF3xMhAgMBAAECggEAE7+K7a9FWXQ1RtwZIp88KHUx4Izv6O/tcwbulvnubwD8
/oUGt1DXJwDTcEnuIRTtKZOoAk9ZA/izDbtWHcMS6MrA+Lm+2XzrhjxSO8IME2sr
K8t7nUGN9LIPqpBc3VcUd7lDMtHWW9I9bHZWKkQ56ePVQnoNDbg38m0uL3h3f7IB
MumPM1NXMq655mBxrKzK1HAEpaf3PIFgSqO9tvM1fcfcPrVLLAloHjjKI/SiS45E
ZQZLZb2gHuIx+qCTpWduQ5yN9ViJ2L/qUvZW59B7qBeTveP/aMV5Kzlo8+Er8mcc
7Hk1Wd2nt85nGYJxrGeStfqybwIdmGvdM0BY7fB8LQKBgQD7JZN96snLQjHBLAOC
lLrcthakle+9J7r53CtmxstyKCGYK+cwmEBDGio2ALHR9ITcd4ilU6JjgnxvmOUe
6WcedA6zao8VHqVhuFL8Ce6mpA6/LaoeHtcY/wvUEQ3e0K/0iT2CAsH+12xL636q
RUACElDq8Jp7jh38a14BBhB8BQKBgQDf5UX4Wl7PiQZtcAEiR0zoaRuU/4DO14Bf
ACDGKnJc5EDGG90srgBaNk7JwOSg1NVFxS8u/geXmRuMQvGYarpsVPeZG4xvpe9X
SizwGflzK5q4AH33oDL2kvqWi9GhkGLZKSLOLIzd0i1HMS7Ko2EB2rUmCx4OvqvO
ZCGyB3lBbQKBgQDxLPGJbungFi4fejvYrykPAJGX9iBmPnwQq3zGUstWUfGI50g5
Y0v65Gp6t4oLvEvGR8fiNAFynAERTfthBvSuyva/FupWdrqMr+yI+qTCRDOhJaID
EMywxWO/f60ZNsByDUUSz8EqEAeAlKJrstq34ozwQKOpWR20pAp+4yr7XQKBgQDX
nwsamZWTUshA3swIwhfb/1WT0div2rSDSTFHBxvqP9vtrmn7nHs0ZfbMsBq+lRnr
vnGpVPXk1ovEMbhP7AErUUy+Q9ykrW5pZ0MN3EXy13yCVd76emp6MqRoFbFGYjIA
J3CglCD5g28dj80bU+qZiZJJWA2Tb6cv9hjJRg9NpQKBgEGpUOLDRyI0evPMDs3C
B3h0z3OuTbCDgm4NTAzjctpyAdza69edIgyxJTJlgtFU9/4PItwLINFY8usIFaxW
s5gboYyInT73RsLxyCN4Cp1BCaxxLocwF5qXNqhmgJQ8f+yjCRq7tfuxLn5LZfWa
ss1kHL76NvaQijn4N8fqwpy/
-----END PRIVATE KEY-----
"""


def create_test_token(clerk_user_id: str, username: str = "testuser", email: str = "test@example.com") -> str:
    """Create a test Clerk-compatible JWT token."""
    payload = {
        "sub": clerk_user_id,
        "username": username,
        "email": email,
        "iat": int(time.time()),
        "exp": int(time.time()) + 3600,
        "iss": "https://test.clerk.dev",
        "aud": "test-audience",
    }
    return jwt.encode(payload, TEST_PRIVATE_KEY, algorithm="RS256", headers={"kid": "test-key"})


def decode_test_token(token: str) -> dict:
    """Decode a test token without verification."""
    return jwt.decode(token, options={"verify_signature": False})


# Test override for get_current_user that doesn't verify JWKS
bearer_scheme = HTTPBearer(auto_error=False)


def get_test_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid test token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or not credentials.credentials:
        raise credentials_exception

    # Decode without verification (test only)
    try:
        payload = decode_test_token(credentials.credentials)
    except Exception:
        raise credentials_exception

    clerk_user_id = str(payload.get("sub") or "")
    if not clerk_user_id:
        raise credentials_exception

    user = db.scalar(select(User).where(User.clerk_user_id == clerk_user_id))
    if user is None:
        user = User(
            clerk_user_id=clerk_user_id,
            username=str(payload.get("username") or f"user_{clerk_user_id[:8]}")[:100],
            email=payload.get("email"),
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def client():
    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    # Override the auth dependency for tests
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = get_test_current_user

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture
def test_user():
    """Create a test user in the database."""
    db = SessionLocal()
    try:
        user = User(
            clerk_user_id="user_test123",
            username="testuser",
            email="test@example.com",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


@pytest.fixture
def auth_headers(test_user):
    """Generate auth headers with a valid Clerk JWT."""
    token = create_test_token(test_user.clerk_user_id, test_user.username, test_user.email)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def second_user():
    """Create a second test user."""
    db = SessionLocal()
    try:
        user = User(
            clerk_user_id="user_test456",
            username="seconduser",
            email="second@example.com",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


@pytest.fixture
def second_user_headers(second_user):
    token = create_test_token(second_user.clerk_user_id, second_user.username, second_user.email)
    return {"Authorization": f"Bearer {token}"}


def create_room(client, headers, name="Room"):
    response = client.post("/rooms/", json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()
