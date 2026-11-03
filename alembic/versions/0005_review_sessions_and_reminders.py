"""review sessions composite card ownership and reminder delivery state

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("review_sessions", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_review_sessions_current_card_id_cards",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_review_sessions_current_card_id_user_id_cards",
            "cards",
            ["current_card_id", "user_id"],
            ["id", "user_id"],
            ondelete="CASCADE",
        )

    with op.batch_alter_table("reminders", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'sent'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "attempts",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(
            sa.Column("last_error_type", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )
        batch_op.create_check_constraint(
            "ck_reminders_status",
            "status IN ('delivering', 'sent', 'failed')",
        )
        batch_op.create_check_constraint(
            "ck_reminders_attempts",
            "attempts >= 1",
        )


def downgrade() -> None:
    with op.batch_alter_table("reminders", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_reminders_attempts", type_="check")
        batch_op.drop_constraint("ck_reminders_status", type_="check")
        batch_op.drop_column("updated_at")
        batch_op.drop_column("last_error_type")
        batch_op.drop_column("attempts")
        batch_op.drop_column("status")

    with op.batch_alter_table("review_sessions", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_review_sessions_current_card_id_user_id_cards",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_review_sessions_current_card_id_cards",
            "cards",
            ["current_card_id"],
            ["id"],
            ondelete="SET NULL",
        )
