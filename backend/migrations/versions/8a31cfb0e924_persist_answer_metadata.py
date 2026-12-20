"""Persist citation references and answer coverage without backfilling historical rows."""

from alembic import op
import sqlalchemy as sa

revision = "8a31cfb0e924"
down_revision = "da7c0d4bf89f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("coverage_status", sa.String(20), nullable=True))
    op.create_check_constraint(
        "ck_messages_coverage_status", "messages",
        "coverage_status IS NULL OR "
        "(role = 'assistant' AND coverage_status IN ('sufficient', 'partial', 'missing'))",
    )
    op.add_column("message_sources", sa.Column("reference", sa.Text(), nullable=True))
    op.create_unique_constraint(
        "uq_message_sources_message_reference", "message_sources", ["message_id", "reference"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_message_sources_message_reference", "message_sources", type_="unique")
    op.drop_column("message_sources", "reference")
    op.drop_constraint("ck_messages_coverage_status", "messages", type_="check")
    op.drop_column("messages", "coverage_status")
