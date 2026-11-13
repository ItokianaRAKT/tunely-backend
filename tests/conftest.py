import atexit
import os
import sys
import tempfile

# A unique path per run: two pytest processes (or a stale run) must not
# share one file, or one process's drop/create corrupts the other's reads.
_fd, TEST_DB_PATH = tempfile.mkstemp(prefix="tunely_test_", suffix=".db")
os.close(_fd)
os.remove(TEST_DB_PATH)
atexit.register(lambda: os.path.exists(TEST_DB_PATH) and os.remove(TEST_DB_PATH))
os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{TEST_DB_PATH}"
# Keep the background lock loop out of the test suite: TestClient runs the
# lifespan, and a live 1s tick would hit InnerTube.
os.environ["ENABLE_LOCK_SCHEDULER"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine, get_db
from app.main import app
from app.models import (  # noqa: F401
    Participant,
    Playlist,
    PlaylistTrack,
    Room,
    Track,
    TrackProposal,
    User,
    Vote,
)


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

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def register_user(client, email, username, password="password123"):
    response = client.post(
        "/auth/register",
        json={"email": email, "username": username, "password": password},
    )
    assert response.status_code == 201, response.text
    return response.json()


def auth_headers(client, email, password="password123"):
    response = client.post(
        "/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}