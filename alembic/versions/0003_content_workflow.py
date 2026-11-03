"""content workflow

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sources", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column("external_message_id", sa.String(length=128), nullable=True)
        )
        batch_op.drop_constraint("ck_sources_status", type_="check")
        batch_op.create_check_constraint(
            "ck_sources_status",
            "status IN ('pending', 'drafted', 'accepted', 'discarded', 'failed')",
        )
        batch_op.create_unique_constraint(
            "uq_sources_user_id_external_message_id",
            ["user_id", "external_message_id"],
        )

    with op.batch_alter_table("cards", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("source_quote", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("confidence", sa.String(length=16), nullable=True))
        batch_op.create_check_constraint(
            "ck_cards_confidence",
            "confidence IS NULL OR confidence IN ('high', 'medium', 'low')",
        )

    with op.batch_alter_table("processed_events", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                server_default=sa.text("'completed'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "attempts",
                sa.Integer(),
                server_default=sa.text("1"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("last_error_type", sa.String(length=64), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_processed_events_status",
            "status IN ('processing', 'completed', 'failed')",
        )
        batch_op.create_check_constraint(
            "ck_processed_events_attempts",
            "attempts >= 1",
        )


def downgrade() -> None:
    with op.batch_alter_table("processed_events", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_processed_events_attempts", type_="check")
        batch_op.drop_constraint("ck_processed_events_status", type_="check")
        batch_op.drop_column("last_error_type")
        batch_op.drop_column("updated_at")
        batch_op.drop_column("attempts")
        batch_op.drop_column("status")

    with op.batch_alter_table("cards", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_cards_confidence", type_="check")
        batch_op.drop_column("confidence")
        batch_op.drop_column("source_quote")

    # 0002 的状态约束不含 discarded；降级时保留来源内容并将状态归一为 failed。
    op.execute(
        sa.text("UPDATE sources SET status = 'failed' WHERE status = 'discarded'")
    )
    with op.batch_alter_table("sources", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "uq_sources_user_id_external_message_id",
            type_="unique",
        )
        batch_op.drop_constraint("ck_sources_status", type_="check")
        batch_op.create_check_constraint(
            "ck_sources_status",
            "status IN ('pending', 'drafted', 'accepted', 'failed')",
        )
        batch_op.drop_column("external_message_id")
