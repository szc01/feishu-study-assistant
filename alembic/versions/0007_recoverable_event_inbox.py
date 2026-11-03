"""recoverable event inbox

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("processed_events", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("claim_token", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("message_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("chat_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("chat_type", sa.String(length=16), nullable=True))
        batch_op.add_column(
            sa.Column("sender_open_id", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column("sender_type", sa.String(length=32), nullable=True)
        )
        batch_op.add_column(sa.Column("text", sa.Text(), nullable=True))

    op.create_index(
        "ix_processed_events_status_updated_at",
        "processed_events",
        ["status", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_processed_events_status_updated_at",
        table_name="processed_events",
    )
    with op.batch_alter_table("processed_events", recreate="always") as batch_op:
        batch_op.drop_column("text")
        batch_op.drop_column("sender_type")
        batch_op.drop_column("sender_open_id")
        batch_op.drop_column("chat_type")
        batch_op.drop_column("chat_id")
        batch_op.drop_column("message_id")
        batch_op.drop_column("claim_token")
