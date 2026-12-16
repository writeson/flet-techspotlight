"""Alembic environment for the heatmap SQLite database.

- **Database location.** ``-x db=<path>`` wins, then a ``sqlalchemy.url``
  set on the Alembic config (the tests do this), then the shared resolution
  in ``heatmap_shared.db``: ``HEATMAP_DATA_DB``, else
  ``<repo-root>/database/heatmap_data.db``.
- **Autogenerate** diffs ``heatmap_shared.models`` against the database.
  Only the tables in ``MANAGED_TABLES`` are compared: the SpatiaLite tables,
  their R-tree indexes and SpatiaLite's metadata tables belong to the
  boundary loaders and are never reflected.
- **SQLite batch mode** (``render_as_batch``): SQLite's ``ALTER TABLE``
  cannot add constraints or change columns, so Alembic rebuilds the table
  (create a copy, move the rows, drop the old table, rename the copy).
- **Legacy ``ALTER TABLE``.** The database holds SpatiaLite triggers that
  call SpatiaLite functions. Modern SQLite re-checks every trigger and view
  when a table is renamed and fails on those unknown functions, so
  migrations run with ``PRAGMA legacy_alter_table=ON``. Migrations that
  rebuild a table a view depends on drop and recreate that view themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from logging.config import fileConfig
from typing import Any

from alembic import context
from heatmap_shared.db import db_path
from heatmap_shared.models import MANAGED_TABLES
from sqlalchemy import create_engine, event
from sqlmodel import SQLModel

config = context.config
if config.config_file_name is not None and config.attributes.get(
    "configure_logger", True
):
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def _database_url() -> str:
    """Resolve the SQLite URL to migrate."""
    override = context.get_x_argument(as_dictionary=True).get("db")
    if override:
        return f"sqlite:///{override}"
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return f"sqlite:///{db_path()}"


def include_name(name: str | None, type_: str, parent_names: Mapping[Any, Any]) -> bool:
    """Reflect only the tables the migrations manage.

    Filtering by name before reflection means SpatiaLite tables (whose
    geometry columns SQLAlchemy cannot reflect) are never even read.
    """
    if type_ == "table":
        return name in MANAGED_TABLES
    return True


def run_migrations_offline() -> None:
    """Emit the migration SQL without connecting (``alembic upgrade --sql``)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        include_name=include_name,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run the migrations against the database."""
    engine = create_engine(_database_url())

    @event.listens_for(engine, "connect")
    def _configure_connection(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA legacy_alter_table=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_name=include_name,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
