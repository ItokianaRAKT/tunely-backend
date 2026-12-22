from datetime import UTC, datetime, timedelta

from conftest import create_room
from sqlalchemy import select, update
from test_ws import (
    add_tracks,
    receive,
    token_of,
    unverified_ws_tokens,  # noqa: F401  (autouse fixture)
)

from app.database import SessionLocal
from app.models.room import Room
from app.models.track import Track
from app.routes import ws as ws_module


def age_room(code, days):
    with SessionLocal() as db:
        db.execute(
            update(Room)
            .where(Room.code == code)
            .values(last_activity_at=datetime.now(UTC) - timedelta(days=days))
        )
        db.commit()


def test_rooms_idle_for_seven_days_expire(client, auth_headers):
    old = create_room(client, auth_headers)["code"]
    recent = create_room(client, auth_headers)["code"]
    reopened = create_room(client, auth_headers)["code"]
    age_room(old, 8)
    age_room(recent, 6)
    age_room(reopened, 8)
    with client.websocket_connect(
        f"/rooms/{reopened}/ws", subprotocols=[token_of(auth_headers)]
    ) as s:
        receive(s, "ROOM_STATE")
        with SessionLocal() as db:
            assert ws_module.expire_idle_rooms(db) == [old]  # the open socket keeps reopened
    with SessionLocal() as db:
        assert ws_module.expire_idle_rooms(db) == []  # leaving restarted its countdown
        left = set(db.scalars(select(Room.code)).all())
    assert left == {recent, reopened}


def test_expiry_deletes_the_room_tracks(client, auth_headers):
    code = create_room(client, auth_headers)["code"]
    with client.websocket_connect(f"/rooms/{code}/ws", subprotocols=[token_of(auth_headers)]) as s:
        receive(s, "ROOM_STATE")
        add_tracks(s, "aaaaaaaaaaa")
    age_room(code, 8)
    with SessionLocal() as db:
        ws_module.expire_idle_rooms(db)
        assert db.scalars(select(Track).where(Track.room_code == code)).all() == []
