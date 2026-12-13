"""restrict project source types

Revision ID: f79bd57b23f5
Revises: e2b4a575a3c3
Create Date: 2026-12-12 21:22:23.934021

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f79bd57b23f5'
down_revision: Union[str, Sequence[str], None] = 'e2b4a575a3c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Reject legacy project sources before restricting mode/source combinations."""
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                uploaded_folder_count BIGINT;
                incompatible_project_count BIGINT;
            BEGIN
                SELECT count(*) INTO uploaded_folder_count
                FROM projects
                WHERE source_type = 'uploaded_folder';

                SELECT count(*) INTO incompatible_project_count
                FROM projects
                WHERE NOT (
                    (mode = 'code' AND source_type = 'github_repo')
                    OR (mode = 'documentation' AND source_type = 'uploaded_file')
                );

                IF uploaded_folder_count > 0 OR incompatible_project_count > 0 THEN
                    RAISE EXCEPTION
                        'Project source migration aborted: found % uploaded_folder records and % projects incompatible with the new mode/source rule. Review and resolve these records manually; no records were changed.',
                        uploaded_folder_count,
                        incompatible_project_count;
                END IF;
            END
            $$;
            """
        )
    )
    op.drop_constraint("ck_projects_source_type", "projects", type_="check")
    op.create_check_constraint(
        "ck_projects_mode_source_type",
        "projects",
        "(mode = 'code' AND source_type = 'github_repo') OR "
        "(mode = 'documentation' AND source_type = 'uploaded_file')",
    )


def downgrade() -> None:
    """Restore the previous source-type check constraint."""
    op.drop_constraint(
        "ck_projects_mode_source_type", "projects", type_="check"
    )
    op.create_check_constraint(
        "ck_projects_source_type",
        "projects",
        "source_type IN ('github_repo', 'uploaded_folder', 'uploaded_file')",
    )
