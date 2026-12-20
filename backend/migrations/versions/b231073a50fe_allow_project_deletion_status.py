"""Allow a durable project deletion marker."""

from alembic import op

revision = "b231073a50fe"
down_revision = "8a31cfb0e924"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_projects_status", "projects", type_="check")
    op.create_check_constraint("ck_projects_status", "projects",
                               "status IN ('pending','processing','ready','failed','deleting')")


def downgrade() -> None:
    # PostgreSQL refuses this change until outstanding deletions have finished.
    op.drop_constraint("ck_projects_status", "projects", type_="check")
    op.create_check_constraint("ck_projects_status", "projects",
                               "status IN ('pending','processing','ready','failed')")
