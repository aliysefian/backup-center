"""Per-destination replication start time and minimum immutable retention.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("storage_repositories") as batch:
        batch.add_column(sa.Column("replication_time_utc", sa.String(5)))
        batch.add_column(sa.Column("min_retention_days", sa.Integer, nullable=False, server_default="0"))


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup to preserve destination policies")
