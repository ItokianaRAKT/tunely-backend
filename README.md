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

The WebSocket endpoint takes the same token as a query parameter: `WS /rooms/{code}/ws?token=<clerk-session-jwt>`.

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

### Rooms & Queue

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/rooms/` | Create a room; creator becomes host |
| `GET` | `/rooms/{code}` | Room details + participants |
| `DELETE` | `/rooms/{code}` | Delete a room (host only) |
| `POST` | `/rooms/{code}/join` | Join a room and persist membership |
| `POST` | `/rooms/{code}/leave` | Leave (host must transfer first) |
| `POST` | `/rooms/{code}/transfer` | Transfer host role by username |
| `GET` | `/rooms/{code}/tracks` | Queue sorted by votes, then age |
| `POST` | `/rooms/{code}/tracks` | Propose a track |
| `DELETE` | `/rooms/{code}/tracks/{track_id}` | Remove a queued track (proposer or host) |
| `POST` | `/rooms/{code}/tracks/{track_id}/like` | Upvote (+1) |
| `DELETE` | `/rooms/{code}/tracks/{track_id}/like` | Remove upvote |
| `POST` | `/rooms/{code}/tracks/{track_id}/dislike` | Downvote (-1) |
| `DELETE` | `/rooms/{code}/tracks/{track_id}/dislike` | Remove downvote |
| `GET` | `/rooms/{code}/current` | Currently playing track |
| `POST` | `/rooms/{code}/current/next` | Skip to next track (host only) |

### WebSocket events

Connect to `/rooms/{code}/ws` with the Clerk JWT as the WebSocket subprotocol (`new WebSocket(url, token)`); the server echoes it back. The socket is always accepted first, then closed with `4001` (missing or invalid token), `4004` (room not found), `4003` (not a member), `4403` (kicked) or `1011` (server error).

Incoming: `HOST_PLAY`, `HOST_PAUSE`, `HOST_SEEK`, `HOST_SKIP`, `ADD_TRACK` / `PROPOSE_TRACK`, `REMOVE_TRACK`, `TOGGLE_VOTE` / `LIKE`, `UNLIKE` / `DISLIKE`, `VOTE_SKIP` / `SKIP`, `UPDATE_ROOM_SETTINGS`, `KICK_PARTICIPANT`.

Outgoing: `ROOM_STATE`, `ERROR` (sent only to the sender: `{action, code}`, e.g. `ADD_TRACK` with `TRACK_NOT_FOUND`, `DUPLICATE_TRACK`, `MISSING_TITLE`, `NOT_A_MEMBER`; any command that fails server-side answers `SERVER_ERROR` and keeps the socket open), `SYNC_PLAY`, `SYNC_PAUSE`, `track_added`, `track_removed`, `vote_changed`, `queue_updated`, `SKIP_VOTES_UPDATE`, `ROOM_SETTINGS_UPDATED`, `participant_joined`, `participant_left`, `participant_kicked`, `host_transferred`, `room_closed`.

`ROOM_STATE.participants` lists the people currently connected (several devices of one account count once), and the vote-skip majority is taken among them.

The equivalent REST actions emit the same events, with camelCase payload keys (`trackId`, `voteCount`, `userId`, `queue`) and a `serverTime` field.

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
│   │   ├── rooms.py         # rooms, queue, votes, skip
│   │   └── ws.py            # WebSocket manager + handlers
│   ├── schemas/             # Pydantic request/response models
│   └── services/            # Queue + player helpers
├── alembic/versions/        # Schema migrations
├── scripts/                 # Reset, schema reference and seed data
├── tests/                   # pytest suite (SQLite)
├── requirements.txt
├── requirements-dev.txt
└── README.md
```
