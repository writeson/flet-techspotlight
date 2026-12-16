"""The migrations build the schema the models describe, both ways."""

from __future__ import annotations

import sqlite3

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from conftest import alembic_config
from heatmap_shared.models import MANAGED_TABLES
from heatmap_shared.schema import (
    SCHEMA_HEAD,
    SchemaVersionError,
    current_revision,
    require_schema_head,
)


def _objects(db_path) -> set[tuple[str, str]]:
    connection = sqlite3.connect(db_path)
    try:
        return set(
            connection.execute(
                "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        )
    finally:
        connection.close()


def test_upgrade_creates_every_managed_table_and_view(migrated_db):
    objects = _objects(migrated_db)
    assert {name for kind, name in objects if kind == "table"} == MANAGED_TABLES | {
        "alembic_version"
    }
    assert {name for kind, name in objects if kind == "view"} == {
        "v_payments_state",
        "v_payments_merchant",
    }


def test_models_match_migrations(migrated_db):
    # alembic check raises when autogenerate would emit any operation.
    command.check(alembic_config(migrated_db))


def test_check_detects_drift(migrated_db):
    connection = sqlite3.connect(migrated_db)
    connection.execute("ALTER TABLE merchants ADD COLUMN stray TEXT")
    connection.close()
    with pytest.raises(CommandError):
        command.check(alembic_config(migrated_db))


def test_downgrade_to_base_and_upgrade_again(migrated_db):
    config = alembic_config(migrated_db)
    command.downgrade(config, "base")
    assert _objects(migrated_db) == {("table", "alembic_version")}
    command.upgrade(config, "head")
    command.check(config)


def test_schema_head_constant_matches_migrations(migrated_db):
    script = ScriptDirectory.from_config(alembic_config(migrated_db))
    assert script.get_current_head() == SCHEMA_HEAD
    connection = sqlite3.connect(migrated_db)
    try:
        assert current_revision(connection) == SCHEMA_HEAD
        require_schema_head(connection)
    finally:
        connection.close()


def test_require_schema_head_rejects_older_databases(empty_db):
    command.upgrade(alembic_config(empty_db), "0003")
    connection = sqlite3.connect(empty_db)
    try:
        with pytest.raises(SchemaVersionError, match="alembic upgrade head"):
            require_schema_head(connection)
    finally:
        connection.close()


def test_0004_deletes_old_payments_and_adds_merchant_id(empty_db):
    config = alembic_config(empty_db)
    command.upgrade(config, "0003")
    connection = sqlite3.connect(empty_db)
    connection.execute(
        "INSERT INTO payments (created_at, amount_cents, zipcode, state, state_name) "
        "VALUES (1, 100, '10001', 'NY', 'New York')"
    )
    connection.commit()
    connection.close()

    command.upgrade(config, "head")
    connection = sqlite3.connect(empty_db)
    try:
        assert connection.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == 0
        columns = {row[1] for row in connection.execute("PRAGMA table_info(payments)")}
        assert "merchant_id" in columns
        foreign_keys = connection.execute(
            "PRAGMA foreign_key_list(payments)"
        ).fetchall()
        assert [(fk[2], fk[3], fk[4]) for fk in foreign_keys] == [
            ("merchants", "merchant_id", "id")
        ]
    finally:
        connection.close()
