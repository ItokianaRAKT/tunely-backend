from tests.conftest import auth_headers, register_user


def setup_room_with_track(client):
    register_user(client, "vh@example.com", "vh")
    host = auth_headers(client, "vh@example.com")
    room = client.post("/rooms/", json={"name": "Votes"}, headers=host).json()

    register_user(client, "vg@example.com", "vg")
    guest = auth_headers(client, "vg@example.com")
    client.post(f"/rooms/{room['code']}/join", headers=guest)

    track = client.post(
        f"/rooms/{room['code']}/tracks",
        json={"title": "Song", "artist": "Artist", "youtube_id": "VOTE001"},
        headers=host,
    ).json()
    return room["code"], host, guest, track


def test_dislike_lowers_vote_count(client):
    code, host, guest, track = setup_room_with_track(client)

    disliked = client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)
    assert disliked.status_code == 200
    assert disliked.json()["vote_count"] == -1

    queue = client.get(f"/rooms/{code}/tracks", headers=host).json()
    assert queue[0]["vote_count"] == -1


def test_double_dislike_returns_409(client):
    code, _, guest, track = setup_room_with_track(client)

    assert client.post(
        f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest
    ).status_code == 200
    assert client.post(
        f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest
    ).status_code == 409


def test_vote_switches_between_like_and_dislike(client):
    code, host, _, track = setup_room_with_track(client)

    liked = client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=host)
    assert liked.json()["vote_count"] == 1

    switched = client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=host)
    assert switched.status_code == 200
    assert switched.json()["vote_count"] == -1

    switched_back = client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=host)
    assert switched_back.status_code == 200
    assert switched_back.json()["vote_count"] == 1


def test_delete_like_when_disliked_returns_404(client):
    code, _, guest, track = setup_room_with_track(client)

    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)

    assert client.delete(
        f"/rooms/{code}/tracks/{track['id']}/like", headers=guest
    ).status_code == 404


def test_undislike_restores_score_to_zero(client):
    code, host, guest, track = setup_room_with_track(client)

    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)
    client.post(f"/rooms/{code}/tracks/{track['id']}/like", headers=host)

    queue = client.get(f"/rooms/{code}/tracks", headers=host).json()
    assert queue[0]["vote_count"] == 0

    removed = client.delete(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)
    assert removed.status_code == 200
    assert removed.json()["vote_count"] == 1


def test_clear_vote_on_deleted_track_returns_404(client):
    """A vote left orphaned by a raw track deletion must not raise a 500."""
    from fastapi import HTTPException
    from sqlalchemy import text

    from app.database import SessionLocal
    from app.models import Participant, Vote
    from app.services.votes import clear_vote

    code, host, guest, track = setup_room_with_track(client)
    client.post(f"/rooms/{code}/tracks/{track['id']}/dislike", headers=guest)

    db = SessionLocal()
    try:
        proposal_id = track["id"]
        participant = db.query(Participant).filter_by(username="vg").one()
        assert db.query(Vote).filter_by(proposal_id=proposal_id).count() == 1

        # Delete the track without the ORM, so the vote row is left behind.
        db.execute(text("DELETE FROM track_proposals WHERE id = :id"), {"id": proposal_id})
        db.commit()

        try:
            clear_vote(db, participant, proposal_id, -1)
        except HTTPException as exc:
            assert exc.status_code == 404
        else:
            raise AssertionError("Expected HTTPException 404")
    finally:
        db.close()
