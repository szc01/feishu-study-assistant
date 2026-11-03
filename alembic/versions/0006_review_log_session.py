"""review log session ownership

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("review_logs", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.String(length=36), nullable=True))
        batch_op.create_foreign_key(
            "fk_review_logs_session_id_review_sessions",
            "review_sessions",
            ["session_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_index(
        "ix_review_logs_session_id",
        "review_logs",
        ["session_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_review_logs_session_id", table_name="review_logs")
    with op.batch_alter_table("review_logs", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_review_logs_session_id_review_sessions",
            type_="foreignkey",
        )
        batch_op.drop_column("session_id")
