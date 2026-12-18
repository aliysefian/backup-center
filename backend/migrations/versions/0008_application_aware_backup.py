"""Application-aware backups: execution checkpoints and per-snapshot consistency / verification classes (additive).

Existing snapshots receive UNKNOWN / NOT_VERIFIED: nothing is retroactively classified or marked verified.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "application_executions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False, unique=True),
        sa.Column("source_id", sa.String(63), nullable=False),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column("stages", sa.JSON(), nullable=False),
        sa.Column("remote", sa.JSON(), nullable=False),
        sa.Column("artifacts", sa.JSON(), nullable=False),
        sa.Column("info", sa.JSON(), nullable=False),
        sa.Column("remote_cleaned", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_application_executions_source_id", "application_executions", ["source_id"])
    with op.batch_alter_table("snapshots") as batch:
        batch.add_column(sa.Column("consistency_class", sa.String(24), nullable=False, server_default="UNKNOWN"))
        batch.add_column(sa.Column("verification_class", sa.String(24), nullable=False, server_default="NOT_VERIFIED"))
        batch.add_column(sa.Column("application", sa.JSON(), nullable=True))


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup; the application-aware columns are additive and harmless to leave in place")
