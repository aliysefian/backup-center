"""Independent S3 destinations and durable replication jobs.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "storage_repositories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("bucket", sa.String(255), nullable=False),
        sa.Column("endpoint", sa.String(512)),
        sa.Column("region", sa.String(120)),
        sa.Column("prefix", sa.String(200), nullable=False),
        sa.Column("addressing_style", sa.String(16), nullable=False),
        sa.Column("credentials_path", sa.String(512)),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("require_immutability", sa.Boolean, nullable=False),
        sa.Column("assignments", sa.JSON, nullable=False),
        sa.Column("capabilities", sa.JSON, nullable=False),
        sa.Column("last_checked_at", sa.DateTime),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    op.create_table(
        "replication_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("repository_id", sa.String(36), sa.ForeignKey("storage_repositories.id"), nullable=False),
        sa.Column("snapshot_id", sa.String(36), sa.ForeignKey("snapshots.id"), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("available_at", sa.DateTime, nullable=False),
        sa.Column("started_at", sa.DateTime),
        sa.Column("finished_at", sa.DateTime),
        sa.Column("lease_owner", sa.String(80)),
        sa.Column("lease_expires_at", sa.DateTime),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("bytes_done", sa.BigInteger, nullable=False),
        sa.Column("bytes_total", sa.BigInteger, nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("result", sa.JSON),
        sa.Column("cancel_requested", sa.Boolean, nullable=False),
    )
    op.create_index("ix_replication_jobs_repository_id", "replication_jobs", ["repository_id"])
    op.create_index("ix_replication_jobs_snapshot_id", "replication_jobs", ["snapshot_id"])
    op.create_index("uq_replication_repo_snapshot", "replication_jobs", ["repository_id", "snapshot_id"], unique=True)
    op.create_index("ix_replication_queue", "replication_jobs", ["state", "available_at"])
    op.create_table(
        "cloud_recovery_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("repository_id", sa.String(36), sa.ForeignKey("storage_repositories.id"), nullable=False),
        sa.Column("snapshot_id", sa.String(36), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("started_at", sa.DateTime),
        sa.Column("finished_at", sa.DateTime),
        sa.Column("lease_owner", sa.String(80)),
        sa.Column("lease_expires_at", sa.DateTime),
        sa.Column("error", sa.Text),
        sa.Column("result", sa.JSON),
    )
    op.create_index("ix_cloud_recovery_jobs_repository_id", "cloud_recovery_jobs", ["repository_id"])
    op.create_index("ix_cloud_recovery_jobs_snapshot_id", "cloud_recovery_jobs", ["snapshot_id"])
    op.create_index("ix_cloud_recovery_queue", "cloud_recovery_jobs", ["state", "created_at"])


def downgrade() -> None:
    # A downgrade must never remove remote catalog state; restore the pre-upgrade
    # metadata DB from an operator-approved backup instead.
    raise RuntimeError("offsite migration cannot be downgraded without losing replication history")
