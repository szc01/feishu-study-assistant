"""harden foundation constraints

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sources", recreate="always") as batch_op:
        batch_op.create_unique_constraint(
            "uq_sources_id_user_id",
            ["id", "user_id"],
        )
        batch_op.create_check_constraint(
            "ck_sources_status",
            "status IN ('pending', 'drafted', 'accepted', 'failed')",
        )

    with op.batch_alter_table("cards", recreate="always") as batch_op:
        batch_op.create_unique_constraint(
            "uq_cards_id_user_id",
            ["id", "user_id"],
        )
        batch_op.drop_constraint(
            "fk_cards_source_id_sources",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_cards_source_id_user_id_sources",
            "sources",
            ["source_id", "user_id"],
            ["id", "user_id"],
            ondelete="CASCADE",
        )

    with op.batch_alter_table("review_logs", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_review_logs_card_id_cards",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_review_logs_card_id_user_id_cards",
            "cards",
            ["card_id", "user_id"],
            ["id", "user_id"],
            ondelete="CASCADE",
        )

    with op.batch_alter_table("review_sessions", recreate="always") as batch_op:
        batch_op.create_check_constraint(
            "ck_review_sessions_step",
            "step IN ('awaiting_review', 'answer_revealed', 'awaiting_rating')",
        )


def downgrade() -> None:
    with op.batch_alter_table("review_sessions", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_review_sessions_step", type_="check")

    with op.batch_alter_table("review_logs", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_review_logs_card_id_user_id_cards",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_review_logs_card_id_cards",
            "cards",
            ["card_id"],
            ["id"],
            ondelete="CASCADE",
        )

    with op.batch_alter_table("cards", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "fk_cards_source_id_user_id_sources",
            type_="foreignkey",
        )
        batch_op.create_foreign_key(
            "fk_cards_source_id_sources",
            "sources",
            ["source_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.drop_constraint("uq_cards_id_user_id", type_="unique")

    with op.batch_alter_table("sources", recreate="always") as batch_op:
        batch_op.drop_constraint("ck_sources_status", type_="check")
        batch_op.drop_constraint("uq_sources_id_user_id", type_="unique")
