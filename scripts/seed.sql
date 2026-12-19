-- Tunely seed data
-- Clerk users are provisioned by the API from JWTs; these rows are examples.

BEGIN;

INSERT INTO users (clerk_user_id, email, username, is_active)
VALUES ('user_test123', 'test@tunely.com', 'testuser', TRUE)
ON CONFLICT (clerk_user_id) DO NOTHING;

INSERT INTO tracks (id, title, artist, youtube_id, video_id, status)
VALUES
    ('11111111-1111-1111-1111-111111111111', 'Daylight', 'David Kushner', 'MoN9ql6Yymw', 'MoN9ql6Yymw', 'queued'),
    ('22222222-2222-2222-2222-222222222222', 'Escapism', 'RAYE', 'nCvjZCPzLJ8', 'nCvjZCPzLJ8', 'queued'),
    ('33333333-3333-3333-3333-333333333333', 'Blinding Lights', 'The Weeknd', '4NRXx6U8ABQ', '4NRXx6U8ABQ', 'queued');

INSERT INTO playlists (name, description, owner_id)
VALUES
    ('Chill Vibes', 'Ambiance détente', 'user_test123'),
    ('Party Mix', 'Pour faire la fête', 'user_test123');

INSERT INTO playlist_tracks (playlist_id, track_id, position)
VALUES
    (1, '11111111-1111-1111-1111-111111111111', 0),
    (1, '22222222-2222-2222-2222-222222222222', 1),
    (2, '33333333-3333-3333-3333-333333333333', 0);

COMMIT;
