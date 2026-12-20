"""Version indexed sources, update jobs and citations."""
import sqlalchemy as sa
from alembic import op

revision = "731df04a9be2"
down_revision = "b231073a50fe"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("active_generation", sa.Uuid()))
    op.add_column("message_sources", sa.Column("source_revision", sa.String(255)))
    op.add_column("ingestion_jobs", sa.Column("kind", sa.String(24), nullable=False, server_default="initial"))
    op.add_column("ingestion_jobs", sa.Column("target_revision", sa.String(255)))
    op.add_column("ingestion_jobs", sa.Column("base_generation", sa.Uuid()))
    op.add_column("ingestion_jobs", sa.Column("base_source", sa.Text()))
    op.add_column("ingestion_jobs", sa.Column("staged_filename", sa.String(48)))
    op.add_column("ingestion_jobs", sa.Column("cleanup_pending", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM ingestion_jobs WHERE kind <> 'initial')")):
        raise RuntimeError("Cannot downgrade while versioned project data exists.")
    for column in ("cleanup_pending", "staged_filename", "base_source", "base_generation", "target_revision", "kind"):
        op.drop_column("ingestion_jobs", column)
    op.drop_column("message_sources", "source_revision")
    op.drop_column("projects", "active_generation")
