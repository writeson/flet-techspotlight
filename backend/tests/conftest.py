"""Fixtures: a temporary database built by the real migrations, with a tiny
reference data set in place of the census files (which CI doesn't have)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from init_merchants import generate_merchants, insert_merchants, load_states, load_zctas

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

# (zcta5, state_fips, population, density per sq mi, city)
FIXTURE_ZCTAS = [
    ("10001", "36", 32_000, 80_000.0, "New York"),
    ("10002", "36", 75_000, 90_000.0, "New York"),
    ("11201", "36", 60_000, 40_000.0, "Brooklyn"),
    ("12205", "36", 27_000, 1_500.0, "Albany"),
    ("14850", "36", 30_000, 900.0, "Ithaca"),
    ("13820", "36", 18_000, 120.0, "Oneonta"),
    ("94110", "06", 68_000, 30_000.0, "San Francisco"),
    ("94103", "06", 30_000, 25_000.0, "San Francisco"),
    ("90001", "06", 57_000, 16_000.0, "Los Angeles"),
    ("93422", "06", 22_000, 150.0, "Atascadero"),
    ("95482", "06", 40_000, 60.0, "Ukiah"),
    ("82001", "56", 32_000, 300.0, "Cheyenne"),
    ("82601", "56", 30_000, 150.0, "Casper"),
    ("82190", "56", 300, 0.5, "Yellowstone"),
]
FIXTURE_STATES = [
    ("06", "CA", "California"),
    ("36", "NY", "New York"),
    ("56", "WY", "Wyoming"),
]


def alembic_config(db_path: Path) -> Config:
    """An Alembic config for the real migrations, aimed at ``db_path``."""
    config = Config(str(MIGRATIONS_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture
def empty_db(tmp_path: Path) -> Path:
    """A path for a database that doesn't exist yet."""
    return tmp_path / "heatmap_test.db"


@pytest.fixture
def migrated_db(empty_db: Path) -> Path:
    """A database at the schema head, with no data."""
    command.upgrade(alembic_config(empty_db), "head")
    return empty_db


@pytest.fixture
def reference_db(migrated_db: Path) -> Path:
    """A database at the schema head with the fixture reference data."""
    connection = sqlite3.connect(migrated_db)
    connection.executemany("INSERT INTO us_states VALUES (?, ?, ?)", FIXTURE_STATES)
    connection.executemany(
        "INSERT INTO zcta_state_mapping (zcta5, population, state_fips, pct_area, "
        "is_dominant) VALUES (?, ?, ?, 100.0, 1)",
        [(z, pop, state) for z, state, pop, _, _ in FIXTURE_ZCTAS],
    )
    connection.executemany(
        "INSERT INTO zcta_density (zcta5, land_area_sq_mi, population, "
        "density_per_sq_mi, state_fips, city) VALUES (?, ?, ?, ?, ?, ?)",
        [(z, pop / d, pop, d, state, city) for z, state, pop, d, city in FIXTURE_ZCTAS],
    )
    connection.commit()
    connection.close()
    return migrated_db


@pytest.fixture
def merchant_db(reference_db: Path) -> Path:
    """The reference database plus 200 fixture merchants: ready for the
    generator and the API."""
    connection = sqlite3.connect(reference_db)
    rows = generate_merchants(
        load_zctas(connection), load_states(connection), count=200, aspen=30, seed=1
    )
    insert_merchants(connection, rows, replace=False)
    connection.commit()
    connection.close()
    return reference_db
