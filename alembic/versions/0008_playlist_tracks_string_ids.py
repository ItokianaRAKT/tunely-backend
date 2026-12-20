"""Store playlist_tracks.track_id as the string track id.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    column = next(
        c for c in sa.inspect(bind).get_columns("playlist_tracks") if c["name"] == "track_id"
    )
    # Fresh databases already get VARCHAR(36) + FK from the current 0003;
    # only legacy PostgreSQL databases still hold an integer here.
    if bind.dialect.name != "postgresql" or not isinstance(column["type"], sa.Integer):
        return
    op.execute(
        "ALTER TABLE playlist_tracks ALTER COLUMN track_id TYPE VARCHAR(36) USING track_id::text"
    )
    # NOT VALID: enforce the FK for new rows without deleting legacy rows
    # that point at integer ids no track has anymore.
    op.execute(
        "ALTER TABLE playlist_tracks ADD CONSTRAINT fk_playlist_tracks_track_id_tracks "
        "FOREIGN KEY (track_id) REFERENCES tracks (id) ON DELETE CASCADE NOT VALID"
    )


def downgrade() -> None:
    # No-op: string track ids cannot be cast back to integers.
    pass
