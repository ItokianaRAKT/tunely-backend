"""Add tracks.proposed_by_user_id and vote_count to databases migrated before 0003's rewrite.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _track_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("tracks")}


def upgrade() -> None:
    # Fresh databases already get these columns from the current 0003.
    existing = _track_columns()
    with op.batch_alter_table("tracks") as batch_op:
        if "proposed_by_user_id" not in existing:
            batch_op.add_column(
                sa.Column("proposed_by_user_id", sa.String(length=64), nullable=True)
            )
            batch_op.create_foreign_key(
                "fk_tracks_proposed_by_user_id_users",
                "users",
                ["proposed_by_user_id"],
                ["clerk_user_id"],
                ondelete="SET NULL",
            )
        if "vote_count" not in existing:
            batch_op.add_column(
                sa.Column("vote_count", sa.Integer(), nullable=False, server_default="0")
            )


def downgrade() -> None:
    # No-op: on fresh databases these columns belong to 0003.
    pass
