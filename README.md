# Tunely API

Real-time collaborative playlist API. Create rooms, propose songs by title and artist, vote — the most voted tracks play first.

## Tech Stack

- **Python 3.11+**
- **FastAPI** — async web framework
- **SQLAlchemy 2.0** — ORM (`mapped_column` style)
- **PostgreSQL** — database
- **psycopg 3** — PostgreSQL driver
- **Pydantic v2** — data validation
- **python-jose + bcrypt** — JWT auth
- **Uvicorn** — ASGI server
- **WebSockets** — real-time room events

## Prerequisites

- Python 3.11 or higher
- PostgreSQL 12 or higher
- pip

## Installation

```bash
# Clone the repository
git clone https://github.com/ItokianaRAKT/tunely-api.git
cd tunely-api

# Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate  # Linux/macOS
# .venv\Scripts\activate   # Windows

# Install dependencies
pip install -r requirements.txt

# Configure environment variables
cp .env.example .env
# Edit .env with your PostgreSQL credentials and JWT secret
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
| `JWT_SECRET_KEY` | Secret used to sign JWTs | yes (production) | insecure default (refused when `APP_ENV=production`) |
| `APP_ENV` | Runtime environment (`production` triggers strict checks) | no | — |
| `CORS_ORIGINS` | Comma-separated allowed CORS origins (`*` for development) | no | `*` |

Generate a strong JWT secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Database

Create or update the schema with a single command:

```bash
alembic upgrade head
```

Migrations live in `alembic/versions/` and always target the database configured in `.env`. The first revision (`0001`) creates the full schema; future schema changes ship as new revisions. A database created before Alembic was introduced only needs a one-time baseline stamp:

```bash
alembic stamp 0001
alembic upgrade head
```

Alternatives (they bypass the migration history — use at most one of them):

```bash
# Option A — reset script (drops, re-creates and seeds the database)
./scripts/init_db.sh

# Option B — create tables only (no seed), via the ORM
python -m app.init_db
```

To create the database manually first:

```bash
createdb -U your_user tunely
```

## Running

```bash
# Development (with auto-reload)
uvicorn app.main:app --reload

# Production
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

The API is available at `http://127.0.0.1:8000`.

Interactive documentation is available at `http://127.0.0.1:8000/docs` (Swagger UI) or `http://127.0.0.1:8000/redoc` (ReDoc).

## Testing

```bash
pip install -r requirements-dev.txt
pytest
```

Tests run against a temporary SQLite database and need no PostgreSQL instance.

## Endpoints

All `/rooms/*` routes require a Bearer token. Authenticate via `/auth/register` + `/auth/login`.

### Auth

| Method | Endpoint | Description | Status |
|--------|----------|-------------|--------|
| `POST` | `/auth/register` | Create a user (`email`, `username`, `password`) | `201` / `409` |
| `POST` | `/auth/login` | Login with `email` + `password`, returns JWT | `200` / `401` |
| `GET` | `/auth/me` | Current user | `200` / `401` |

### Playlists

| Method | Endpoint | Description | Status |
|--------|----------|-------------|--------|
| `GET` | `/playlists/` | List all playlists | `200` |
| `GET` | `/playlists/{id}` | Get a playlist by ID | `200` / `404` |
| `POST` | `/playlists/` | Create a playlist | `201` |
| `DELETE` | `/playlists/{id}` | Delete a playlist | `200` / `404` |
| `GET` | `/playlists/{id}/tracks` | Get tracks of a playlist (ordered by position) | `200` / `404` |
| `POST` | `/playlists/{id}/tracks` | Add a track to a playlist | `201` / `404` / `409` |
| `DELETE` | `/playlists/{id}/tracks/{track_id}` | Remove a track from a playlist | `200` / `404` |

### Rooms & Queue

| Method | Endpoint | Description | Status |
|--------|----------|-------------|--------|
| `POST` | `/rooms/` | Create a room; creator becomes the host. Returns a 6-char code | `201` |
| `GET` | `/rooms/{code}` | Room details + participants | `200` / `403` / `404` |
| `DELETE` | `/rooms/{code}` | Delete a room (host only) | `200` / `403` / `404` |
| `POST` | `/rooms/{code}/join` | Join a room | `201` / `400` / `404` / `409` |
| `POST` | `/rooms/{code}/leave` | Leave the room; votes and proposals stay active (the host must transfer the role first) | `200` / `400` / `403` / `404` |
| `POST` | `/rooms/{code}/transfer` | Transfer the host role to another participant (host only, keeps a single host) | `200` / `400` / `403` / `404` |
| `GET` | `/rooms/{code}/tracks` | Queue sorted by votes, then age | `200` / `403` / `404` |
| `POST` | `/rooms/{code}/tracks` | Propose a track | `201` / `403` / `404` / `409` |
| `DELETE` | `/rooms/{code}/tracks/{track_id}` | Remove a queued track (proposer only, blocked once it has been liked) | `200` / `403` / `400` / `404` |
| `POST` | `/rooms/{code}/tracks/{track_id}/like` | Upvote a track (+1) | `200` / `403` / `404` / `409` |
| `DELETE` | `/rooms/{code}/tracks/{track_id}/like` | Remove an upvote | `200` / `403` / `404` |
| `POST` | `/rooms/{code}/tracks/{track_id}/dislike` | Downvote a track (-1) | `200` / `403` / `404` / `409` |
| `DELETE` | `/rooms/{code}/tracks/{track_id}/dislike` | Remove a downvote | `200` / `403` / `404` |
| `GET` | `/rooms/{code}/current` | Currently playing track | `200` / `403` / `404` |
| `POST` | `/rooms/{code}/current/next` | Skip to next track (host only) | `200` / `403` / `404` |
| `POST` | `/rooms/{code}/current/pause` | Pause playback (host only); freezes the playback clock | `200` / `403` / `409` |
| `POST` | `/rooms/{code}/current/resume` | Resume playback (host only); shifts the clock forward by the paused duration | `200` / `403` / `409` |

### WebSocket

| Endpoint | Description |
|----------|-------------|
| `WS /rooms/{code}/ws?token=<jwt>` | Room event stream. Requires a room participant token |

Incoming events: `propose_track`, `like`, `unlike`, `dislike`, `undislike`, `skip`, `pause`, `resume` (`pause`/`resume` are host only and silently ignored otherwise).

Outgoing events: `participant_joined`, `participant_left`, `host_transferred`, `track_added`, `track_removed`, `vote_changed`, `queue_updated`, `current_track_changed`, `room_closed`, `next_track_locked`, `playback_paused`, `playback_resumed`.

The same outgoing events are emitted when the equivalent actions are performed over REST.

### Room Rules

- Leaving a room keeps the participant's votes and proposals active: the queue score never drops because someone left.
- A participant who left disappears from the participant list and cannot vote, propose or skip until they join again.
- Rejoining reuses the same participant: past votes stay counted and cannot be cast a second time on the same track.
- Only the host can delete a room, and the host must transfer the role before leaving.
- Only the host can pause or resume playback. Pausing freezes the playback clock, so the T-20s lock of the current track only starts counting again after the resume.

## Request Examples

```bash
BASE=http://localhost:8000

# Register + login
curl -X POST $BASE/auth/register -H "Content-Type: application/json" \
  -d '{"email": "bob@example.com", "username": "bob", "password": "password123"}'
TOKEN=$(curl -s -X POST $BASE/auth/login -H "Content-Type: application/json" \
  -d '{"email": "bob@example.com", "password": "password123"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")

# Create a room and join it
CODE=$(curl -s -X POST $BASE/rooms/ -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"name": "Chill"}' | python -c "import sys,json;print(json.load(sys.stdin)['code'])")
curl -X POST $BASE/rooms/$CODE/join -H "Authorization: Bearer $TOKEN"

# Propose and like a track
curl -X POST $BASE/rooms/$CODE/tracks -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title": "Daylight", "artist": "David Kushner"}'
TRACK_ID=1
curl -X POST $BASE/rooms/$CODE/tracks/$TRACK_ID/like -H "Authorization: Bearer $TOKEN"

# Playlists
curl -X POST $BASE/playlists/ -H "Content-Type: application/json" \
  -d '{"name": "Chill evening", "description": "Relaxed vibes"}'
curl -X POST $BASE/playlists/1/tracks -H "Content-Type: application/json" \
  -d '{"title": "Escapism", "artist": "RAYE", "youtube_id": "nCvjZCPzLJ8"}'
curl $BASE/playlists/1/tracks
```

## Project Structure

```
tunely-api/
├── app/
│   ├── main.py              # FastAPI entry point (routers, CORS)
│   ├── database.py          # DB config + session
│   ├── auth.py              # JWT settings + env guards
│   ├── deps.py              # bcrypt helpers, JWT creation, get_current_user
│   ├── init_db.py           # Table initialization (ORM)
│   ├── models/              # SQLAlchemy models (8 tables)
│   ├── routes/
│   │   ├── auth.py          # register / login / me
│   │   ├── playlists.py     # playlist + track CRUD
│   │   ├── rooms.py         # rooms, queue, votes, skip
│   │   └── ws.py            # WebSocket manager + handlers
│   ├── schemas/             # Pydantic request/response models
│   └── services/
│       ├── queue.py         # Queue sorting + duplicate checks
│       └── player.py        # Skip-to-next logic
├── alembic/
│   ├── env.py               # Migration env (targets the app database)
│   └── versions/            # Versioned migrations (0001 = full baseline)
├── scripts/
│   ├── init_db.sh           # Reset script (drop + create + schema + seed)
│   ├── schema.sql           # SQL schema (all 8 tables)
│   └── seed.sql             # Sample user, playlists and tracks
├── tests/                   # pytest suite (SQLite)
├── alembic.ini              # Alembic config (URL comes from env.py)
├── requirements.txt
├── requirements-dev.txt
└── README.md
```
