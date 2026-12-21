"""Make track columns nullable on databases migrated before 0003 was rewritten.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-20 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Nullable in the models and in the current 0003; older databases made them NOT NULL.
COLUMNS = {
    "room_code": sa.String(length=12),
    "artwork_url": sa.String(length=500),
    "video_id": sa.String(length=32),
    "added_by_user_id": sa.String(length=64),
}


def upgrade() -> None:
    columns = {c["name"]: c for c in sa.inspect(op.get_bind()).get_columns("tracks")}
    with op.batch_alter_table("tracks") as batch_op:
        for name, type_ in COLUMNS.items():
            if name in columns and not columns[name]["nullable"]:
                batch_op.alter_column(name, existing_type=type_, nullable=True)


def downgrade() -> None:
    # No-op: re-adding NOT NULL would fail on rows created since.
    pass
