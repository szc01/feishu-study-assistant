"""one open source per user

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN_STATUSES = "status IN ('pending', 'drafted')"


def upgrade() -> None:
    op.create_index(
        "uq_sources_one_open_per_user",
        "sources",
        ["user_id"],
        unique=True,
        sqlite_where=sa.text(_OPEN_STATUSES),
        postgresql_where=sa.text(_OPEN_STATUSES),
    )


def downgrade() -> None:
    op.drop_index("uq_sources_one_open_per_user", table_name="sources")
