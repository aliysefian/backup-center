"""Remote recovery catalog for fresh-host discovery.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "remote_recovery_points",
        sa.Column("repository_id", sa.String(36), sa.ForeignKey("storage_repositories.id"), primary_key=True),
        sa.Column("snapshot_id", sa.String(36), primary_key=True),
        sa.Column("marker", sa.JSON, nullable=False),
        sa.Column("imported_at", sa.DateTime, nullable=False),
    )


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup to preserve imported recovery history")
