"""alert_state: first_seen_at / notified_at (dedup window only counts real notifications)

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("alert_state") as b:
        b.add_column(sa.Column("first_seen_at", sa.DateTime(), nullable=True))
        b.add_column(sa.Column("notified_at", sa.DateTime(), nullable=True))
    # existing rows were created when "sent" and "seen" were the same moment
    op.execute("UPDATE alert_state SET first_seen_at = last_sent_at, notified_at = last_sent_at WHERE last_sent_at > '1971-01-01'")


def downgrade() -> None:
    with op.batch_alter_table("alert_state") as b:
        b.drop_column("notified_at")
        b.drop_column("first_seen_at")
