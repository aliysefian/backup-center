from alembic import context
from sqlalchemy import create_engine

from backup_center.core.config import get_settings
from backup_center.models import Base

target_metadata = Base.metadata


def _url() -> str:
    return context.get_x_argument(as_dictionary=True).get("url") or get_settings().db_url


def run_migrations_online() -> None:
    eng = create_engine(_url())
    with eng.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
