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
    with op.batch_alter_table("playlists") as batch_op:
        batch_op.add_column(sa.Column("owner_id", sa.String(length=64), nullable=True))
        batch_op.create_index(
            op.f("ix_playlists_owner_id"), ["owner_id"], unique=False
        )
        batch_op.create_foreign_key(
            "fk_playlists_owner_id_users",
            "users",
            ["owner_id"],
            ["clerk_user_id"],
            ondelete="CASCADE",
        )


def downgrade() -> None:
    with op.batch_alter_table("playlists") as batch_op:
        batch_op.drop_constraint("fk_playlists_owner_id_users", type_="foreignkey")
        batch_op.drop_index(op.f("ix_playlists_owner_id"))
        batch_op.drop_column("owner_id")
