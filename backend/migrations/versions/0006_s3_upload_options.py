"""Optional per-repository S3 upload options.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("storage_repositories") as batch:
        batch.add_column(sa.Column("storage_class", sa.String(64)))
        batch.add_column(sa.Column("server_side_encryption", sa.String(16)))
        batch.add_column(sa.Column("kms_key_id", sa.String(512)))


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup to preserve S3 configuration history")
