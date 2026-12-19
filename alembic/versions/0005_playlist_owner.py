"""Scope playlists to their Clerk owner.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "playlists",
        sa.Column("owner_id", sa.String(length=64), nullable=True),
    )
    op.create_index(op.f("ix_playlists_owner_id"), "playlists", ["owner_id"], unique=False)
    op.create_foreign_key(
        "fk_playlists_owner_id_users",
        "playlists",
        "users",
        ["owner_id"],
        ["clerk_user_id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_playlists_owner_id_users", "playlists", type_="foreignkey")
    op.drop_index(op.f("ix_playlists_owner_id"), table_name="playlists")
    op.drop_column("playlists", "owner_id")
