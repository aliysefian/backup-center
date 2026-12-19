"""Read-only Backup Export: catalog of exports published by production servers, last reported status documents, and the read-only export_discovery job kind.

Additive: no existing row is changed. The partial unique index on active jobs is recreated so that an export discovery (SFTP listing, read-only) can
run while an import of the same source is active.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_STATES = "'QUEUED','PREFLIGHT','SOURCE_PREPARATION','DATABASE_BACKUP','FILE_TRANSFER','CHECKSUM_VERIFICATION','ARCHIVE_VERIFICATION','RESTORE_TEST','REPOSITORY_COMMIT','RETRYING'"
_OLD = sa.text(f"state IN ({_STATES}) AND kind NOT IN ('connection_test','app_discovery','infra_discovery')")
_NEW = sa.text(f"state IN ({_STATES}) AND kind NOT IN ('connection_test','app_discovery','infra_discovery','export_discovery')")


def upgrade() -> None:
    op.create_table(
        "export_catalog",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(63), nullable=False),
        sa.Column("export_source_id", sa.String(63), nullable=False),
        sa.Column("export_id", sa.String(40), nullable=False),
        sa.Column("server_id", sa.String(63), nullable=False),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="discovered"),
        sa.Column("completed_at", sa.DateTime(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("artifact_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("imported_at", sa.DateTime(), nullable=True),
        sa.Column("snapshot_id", sa.String(36), nullable=True),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(40), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.UniqueConstraint("source_id", "export_id", name="uq_export_catalog_source_export"),
    )
    op.create_index("ix_export_catalog_state", "export_catalog", ["source_id", "state"])
    op.create_table(
        "export_status",
        sa.Column("source_id", sa.String(63), primary_key=True),
        sa.Column("last_connect_at", sa.DateTime(), nullable=True),
        sa.Column("last_connect_ok", sa.Boolean(), nullable=True),
        sa.Column("last_connect_error", sa.String(300), nullable=True),
        sa.Column("host_key_state", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("status_fetched_at", sa.DateTime(), nullable=True),
        sa.Column("status_generated_at", sa.DateTime(), nullable=True),
        sa.Column("inventory", sa.JSON(), nullable=False),
        sa.Column("schedules", sa.JSON(), nullable=False),
        sa.Column("health", sa.JSON(), nullable=False),
        sa.Column("migration", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.drop_index("uq_one_active_job_per_source", table_name="jobs", sqlite_where=_OLD)
    op.create_index("uq_one_active_job_per_source", "jobs", ["source_id"], unique=True, sqlite_where=_NEW)


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup; the export tables are additive and harmless to leave in place")
