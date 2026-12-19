"""Infrastructure inventory (servers, resources, discovery runs), backup groups, job server key, read-only job kinds exempt from the per-source job limit.

Additive: no existing row is changed. The partial unique index on active jobs is recreated so that read-only discovery jobs can run while a
backup of the same source is active (they never modify anything).

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_STATES = "'QUEUED','PREFLIGHT','SOURCE_PREPARATION','DATABASE_BACKUP','FILE_TRANSFER','CHECKSUM_VERIFICATION','ARCHIVE_VERIFICATION','RESTORE_TEST','REPOSITORY_COMMIT','RETRYING'"
_OLD = sa.text(f"state IN ({_STATES}) AND kind <> 'connection_test'")
_NEW = sa.text(f"state IN ({_STATES}) AND kind NOT IN ('connection_test','app_discovery','infra_discovery')")


def upgrade() -> None:
    op.create_table(
        "infra_servers",
        sa.Column("id", sa.String(63), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("connection_source_id", sa.String(63), nullable=False),
        sa.Column("policy", sa.JSON(), nullable=False),
        sa.Column("discovery", sa.JSON(), nullable=False),
        sa.Column("last_discovery_at", sa.DateTime(), nullable=True),
        sa.Column("last_discovery_status", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "infra_resources",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("server_id", sa.String(63), nullable=False),
        sa.Column("key", sa.String(400), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("parent_key", sa.String(400), nullable=True),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="present"),
        sa.Column("attrs", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False, server_default=""),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("changed_at", sa.DateTime(), nullable=False),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.Column("excluded", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("uq_infra_resource_key", "infra_resources", ["server_id", "key"], unique=True)
    op.create_index("ix_infra_resources_kind", "infra_resources", ["server_id", "kind"])
    op.create_table(
        "infra_discovery_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("server_id", sa.String(63), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="docker"),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_infra_discovery_runs_server", "infra_discovery_runs", ["server_id", "started_at"])
    op.create_table(
        "backup_groups",
        sa.Column("id", sa.String(63), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("server_id", sa.String(63), nullable=True),
        sa.Column("compose_project", sa.String(200), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("schedule", sa.JSON(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_scheduled_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "backup_group_components",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("group_id", sa.String(63), nullable=False),
        sa.Column("source_id", sa.String(63), nullable=False),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("role", sa.String(24), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("depends_on", sa.JSON(), nullable=False),
    )
    op.create_index("ix_backup_group_components_group_id", "backup_group_components", ["group_id"])
    op.create_index("uq_group_component_source", "backup_group_components", ["group_id", "source_id"], unique=True)
    op.create_table(
        "backup_group_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("group_id", sa.String(63), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("schedule_key", sa.String(160), nullable=True, unique=True),
        sa.Column("retry_of", sa.String(36), nullable=True),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("components", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
    )
    op.create_index("ix_backup_group_runs_group_id", "backup_group_runs", ["group_id"])
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("server_key", sa.String(300), nullable=True))
        batch.add_column(sa.Column("deferred_until", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("deferral_reason", sa.String(300), nullable=True))
        batch.create_index("ix_jobs_server_key", ["server_key"])
    op.drop_index("uq_one_active_job_per_source", table_name="jobs", sqlite_where=_OLD)
    op.create_index("uq_one_active_job_per_source", "jobs", ["source_id"], unique=True, sqlite_where=_NEW)


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade metadata DB backup; the inventory tables and job columns are additive and harmless to leave in place")
