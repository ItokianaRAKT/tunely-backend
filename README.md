# Tunely API

Real-time collaborative playlist API. Create rooms, share YouTube links, propose songs and vote — the most voted tracks play first.

Authentication is delegated to **Clerk**: the API verifies Clerk session JWTs against Clerk's JWKS and provisions users on first sight. Real-time room state is synchronized over **WebSocket**; REST is kept for one-shot actions (room creation, join, initial state).

## Tech Stack

- **Python 3.11+**
- **FastAPI** — async web framework
- **SQLAlchemy 2.0** — ORM (`mapped_column` style)
- **PostgreSQL** — database
- **psycopg 3** — PostgreSQL driver
- **Pydantic v2** — data validation
- **PyJWT** — Clerk JWT verification (RS256 via JWKS)
- **Uvicorn** — ASGI server
- **WebSockets** — real-time room events

## Prerequisites

- Python 3.11 or higher
- PostgreSQL 12 or higher
- A Clerk instance (issuer, and optionally audience)

## Installation

```bash
git clone https://github.com/ItokianaRAKT/tunely-api.git
cd tunely-api

python -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt

cp .env.example .env
# Set your PostgreSQL credentials and CLERK_ISSUER (and CLERK_AUDIENCE if used)
```

## Environment Variables

| Variable | Description | Required | Default |
|----------|-------------|----------|---------|
| `DATABASE_USER` | PostgreSQL user | yes | — |
| `DATABASE_PASSWORD` | PostgreSQL password | yes | — |
| `DATABASE_HOST` | Database host | no | `localhost` |
| `DATABASE_PORT` | PostgreSQL port | no | `5432` |
| `DATABASE_NAME` | Database name | no | `tunely` |
| `DATABASE_URL` | Full SQLAlchemy URL override (skips the fields above) | no | — |
| `CLERK_ISSUER` | Clerk issuer, used to derive the JWKS URL | yes | — |
| `CLERK_AUDIENCE` | Expected JWT audience | no | — |
| `CLERK_JWKS_URL` | Explicit JWKS URL override | no | `{CLERK_ISSUER}/.well-known/jwks.json` |
| `CORS_ORIGINS` | Comma-separated allowed origins | no | `http://localhost:5173,http://127.0.0.1:5173` |

`CLERK_ISSUER` and `CLERK_AUDIENCE` are required for token verification; without them every authenticated request is rejected.

## Database

Alembic is the source of truth for the schema.

```bash
# Create the database, apply all migrations and seed it
./scripts/init_db.sh

# Or, with an already-created database:
alembic upgrade head

# Table creation only (no migrations history, no seed):
python -m app.init_db
```

`scripts/schema.sql` is a reference dump of the migrated schema; `scripts/seed.sql` is optional sample data keyed by Clerk user IDs.

## Running

```bash
uvicorn app.main:app --reload              # development
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### Production

- **Run a single worker** (no `--workers N`): connected sockets, skip votes and end-of-track
  timers live in the process memory, so a second worker would split each room in two.
- Set `CORS_ORIGINS` to the frontend's production origin, and point `CLERK_ISSUER` at the
  Clerk **production** instance.
- Run `alembic upgrade head` before starting a new version.
- Rooms that nobody has opened for **7 days** are deleted, with their queue and votes, by a
  sweep that runs at startup and then every hour.

Docs: `http://127.0.0.1:8000/docs`.

## Testing

```bash
pip install -r requirements-dev.txt
pytest
```

Tests run against a temporary SQLite database and need no PostgreSQL or Clerk instance.

## Authentication

All `/rooms/*` and `/playlists/*` routes require a Clerk session token:

```
Authorization: Bearer <clerk-session-jwt>
```

`GET /auth/me` returns the provisioned user for the current token. User creation and login happen in Clerk, not in this API.

Users are created on their first request. Their `username` comes from the token's `username` (or `preferred_username`) claim; Clerk's default session token carries neither, so add it under *Sessions → Customize session token*, e.g. `{"username": "{{user.username}}", "email": "{{user.primary_email_address}}"}`. Without it, users get `user_<last 8 characters of their Clerk id>`.

The WebSocket endpoint takes the same token, as described under [WebSocket events](#websocket-events).

## Endpoints

### Playlists

Playlists are private to their owner.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/playlists/` | List the current user's playlists |
| `GET` | `/playlists/{id}` | Get one of the current user's playlists |
| `POST` | `/playlists/` | Create a playlist |
| `DELETE` | `/playlists/{id}` | Delete a playlist |
| `GET` | `/playlists/{id}/tracks` | Tracks ordered by position |
| `POST` | `/playlists/{id}/tracks` | Add a track |
| `DELETE` | `/playlists/{id}/tracks/{track_id}` | Remove a track |

### Rooms

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/rooms/` | Create a room; creator becomes host |
| `GET` | `/rooms/{code}` | Room details + participants |
| `DELETE` | `/rooms/{code}` | Delete a room (host only) |
| `POST` | `/rooms/{code}/join` | Join a room and persist membership |
| `POST` | `/rooms/{code}/leave` | Leave (host must transfer first) |
| `POST` | `/rooms/{code}/transfer` | Transfer host role by username |

### WebSocket events

Connect to `/rooms/{code}/ws` with the Clerk JWT as the WebSocket subprotocol (`new WebSocket(url, token)`); the server echoes it back. The socket is always accepted first, then closed with `4001` (missing or invalid token), `4004` (room not found), `4003` (not a member), `4403` (kicked) or `1011` (server error).

Incoming: `HOST_PLAY`, `HOST_PAUSE`, `HOST_SEEK`, `HOST_SKIP` (optional `trackId`: ignored unless that track is still playing), `TRACK_DURATION`, `ADD_TRACK` / `PROPOSE_TRACK`, `REMOVE_TRACK`, `TOGGLE_VOTE` / `LIKE`, `UNLIKE` / `DISLIKE`, `VOTE_SKIP` / `SKIP`, `UPDATE_ROOM_SETTINGS`, `KICK_PARTICIPANT`.

Outgoing: `ROOM_STATE`, `ERROR` (sent only to the sender: `{action, code}`, e.g. `ADD_TRACK` with `TRACK_NOT_FOUND`, `DUPLICATE_TRACK`, `MISSING_TITLE`, `NOT_A_MEMBER`; any command that fails server-side answers `SERVER_ERROR` and keeps the socket open), `SYNC_PLAY`, `SYNC_PAUSE`, `track_added`, `track_removed`, `vote_changed`, `queue_updated`, `SKIP_VOTES_UPDATE`, `ROOM_SETTINGS_UPDATED`, `participant_joined`, `participant_left`, `participant_kicked`, `host_transferred`, `room_closed`.

The server moves to the next track by itself when the current one ends (`startAt` + `durationSeconds`, plus 1.5 s). `durationSeconds` starts as the length sent with `ADD_TRACK`; the device that plays the audio (the host, or the room's `playerUserId`) reports the YouTube video's real length with `TRACK_DURATION {trackId, durationSeconds}`.

`ROOM_STATE.participants` lists the people currently connected (several devices of one account count once), and the vote-skip majority is taken among them.

Queue, votes and playback go through the WebSocket only. The REST room actions emit `participant_joined` (join), `participant_left` (leave), `host_transferred` + `ROOM_STATE` (transfer) and `room_closed` (delete). Payload keys are camelCase and every payload carries `serverTime`.

## Project Structure

```
tunely-api/
├── app/
│   ├── main.py              # FastAPI entry point (routers, CORS)
│   ├── database.py          # DB config + session
│   ├── auth.py              # Clerk JWKS verification
│   ├── deps.py              # get_current_user / token resolution
│   ├── init_db.py           # Table creation (ORM)
│   ├── models/              # SQLAlchemy models
│   ├── routes/
│   │   ├── auth.py          # /auth/me
│   │   ├── playlists.py     # owner-scoped playlist CRUD
│   │   ├── rooms.py         # room lifecycle (create, join, leave, transfer, delete)
│   │   └── ws.py            # WebSocket handlers, end-of-track timers, idle-room expiry
│   ├── schemas/             # Pydantic request/response models
│   └── services/            # Queue ordering + YouTube lookup
├── alembic/versions/        # Schema migrations
├── scripts/                 # Reset, schema reference and seed data
├── tests/                   # pytest suite (SQLite)
├── requirements.txt
├── requirements-dev.txt
└── README.md
```
