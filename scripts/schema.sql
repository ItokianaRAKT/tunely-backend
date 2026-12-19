-- Tunely database schema (Clerk + live queue)
-- Mirrors the state produced by alembic upgrade head.

BEGIN;

CREATE TABLE users (
    clerk_user_id VARCHAR(64) PRIMARY KEY,
    email VARCHAR(255) UNIQUE,
    username VARCHAR(100) NOT NULL UNIQUE,
    avatar_url VARCHAR(500),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE rooms (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100),
    code VARCHAR(12) NOT NULL UNIQUE,
    host_id VARCHAR(64) REFERENCES users(clerk_user_id) ON DELETE SET NULL,
    player_user_id VARCHAR(64) REFERENCES users(clerk_user_id) ON DELETE SET NULL,
    mode VARCHAR(10) NOT NULL DEFAULT 'PARTY',
    is_playing BOOLEAN NOT NULL DEFAULT FALSE,
    start_at BIGINT,
    paused_at_position DOUBLE PRECISION NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE room_members (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    user_id VARCHAR(64) NOT NULL REFERENCES users(clerk_user_id) ON DELETE CASCADE,
    role VARCHAR(10) NOT NULL DEFAULT 'guest',
    joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (room_id, user_id)
);

CREATE TABLE tracks (
    id VARCHAR(36) PRIMARY KEY,
    room_code VARCHAR(12) REFERENCES rooms(code) ON DELETE CASCADE,
    title VARCHAR(255) NOT NULL,
    artist VARCHAR(255) NOT NULL,
    artwork_url VARCHAR(500),
    duration_seconds INTEGER NOT NULL DEFAULT 0,
    video_id VARCHAR(32),
    youtube_id VARCHAR(32),
    added_by_user_id VARCHAR(64) REFERENCES users(clerk_user_id) ON DELETE CASCADE,
    proposed_by_user_id VARCHAR(64) REFERENCES users(clerk_user_id) ON DELETE SET NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'queued',
    vote_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_tracks_room_code ON tracks(room_code);

CREATE TABLE votes (
    id SERIAL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL REFERENCES users(clerk_user_id) ON DELETE CASCADE,
    track_id VARCHAR(36) NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    value INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_vote_user_track UNIQUE (user_id, track_id)
);

CREATE TABLE playlists (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    description TEXT,
    owner_id VARCHAR(64) REFERENCES users(clerk_user_id) ON DELETE CASCADE
);
CREATE INDEX ix_playlists_owner_id ON playlists(owner_id);

CREATE TABLE playlist_tracks (
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id VARCHAR(36) NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, track_id)
);

COMMIT;
