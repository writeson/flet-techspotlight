"""Schema-version checks shared by the generator and the loaders.

The Alembic migrations in ``backend/migrations`` own the schema. Programs
that write to the database check that it is at the head revision before
they start, so they never run against a schema they don't match. The check
reads ``alembic_version`` directly, so these programs don't need Alembic
installed.
"""

from __future__ import annotations

import sqlite3

#: The newest migration in ``backend/migrations/versions``. Update it with
#: every new migration; ``backend/tests`` fails when it falls out of step.
SCHEMA_HEAD = "0005"

UPGRADE_HINT = "run `uv run alembic upgrade head` in backend/migrations"


class SchemaVersionError(RuntimeError):
    """The database is not at the schema revision this code expects."""


def current_revision(connection: sqlite3.Connection) -> str | None:
    """Return the database's Alembic revision.

    :param connection: An open SQLite connection.
    :returns: The revision id, or None when the database has never been
        migrated (no ``alembic_version`` table, or an empty one).
    """
    has_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
    ).fetchone()
    if not has_table:
        return None
    row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def require_schema_head(connection: sqlite3.Connection) -> None:
    """Raise unless the database is at ``SCHEMA_HEAD``.

    :param connection: An open SQLite connection.
    :raises SchemaVersionError: With a message telling the user what to run.
    """
    revision = current_revision(connection)
    if revision != SCHEMA_HEAD:
        found = revision or "none (not under Alembic yet)"
        raise SchemaVersionError(
            f"database schema revision is {found}, expected {SCHEMA_HEAD}: "
            f"{UPGRADE_HINT}"
        )
