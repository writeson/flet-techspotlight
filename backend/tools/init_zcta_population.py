"""Load the ``zcta_population`` table from the Dexter census extract.

``zcta_population`` holds the 2020 population of every (state, ZCTA) pair,
with the ZCTA's postal name and principal place. Rows come from two sources:

1. ``database/data_src/dexter_2631286119_extract.csv``, a latin-1 CSV with a
   header row and a definitions row. Each field is cleaned: whitespace
   trimmed, blanks become NULL, and commas are stripped from numbers.
   ``ZIPName`` ("Moody, AL") is split on its last comma into ``zip_name``
   ("Moody") and ``state2`` ("AL"). A qualifier such as " (PO Boxes)"
   after the abbreviation is dropped, and four rows whose state abbreviation
   was cut off in the source take it from the state FIPS code instead.
2. **Backfill** for the ZCTAs in ``zcta_state_mapping`` that the extract
   doesn't list (all single-state): one row with the mapping's population as
   both the state portion and the total, ``pct_state`` 100, and ``state2``
   from the state's FIPS code. Everything else is NULL.

``verify_zcta_population.py`` checks the result independently: run it after
loading.

The table itself is created by the Alembic migrations. This script only
replaces its rows (in one transaction), and it needs ``zcta_state_mapping``
loaded first. ``init_reference_tables.py`` calls it as part of a full load;
run it on its own only to reload this one table:

    cd backend/tools
    uv run python init_zcta_population.py
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

from heatmap_shared.db import DB_PATH
from heatmap_shared.schema import SchemaVersionError, require_schema_head

REPO_ROOT = Path(__file__).resolve().parents[2]
DEXTER_CSV = REPO_ROOT / "database" / "data_src" / "dexter_2631286119_extract.csv"

COLUMNS = (
    "state",
    "zcta5",
    "zip_name",
    "pct_cbsa_type_20",
    "place_name",
    "pop20_zcta_state",
    "zip_tot_pop",
    "pct_state",
    "state2",
    "alt_zips",
    "tot_pop_acs",
)

# State FIPS -> abbreviation for the four source rows whose ZIPName was cut
# off before the state abbreviation (ZCTAs 93042, 21746, 23891, 25185).
TRUNCATED_ROW_STATES = {"06": "CA", "24": "MD", "51": "VA", "54": "WV"}

Row = tuple[
    str,
    str,
    str | None,
    float | None,
    str | None,
    int | None,
    int | None,
    float | None,
    str | None,
    str | None,
    int | None,
]


def _text(value: str) -> str | None:
    cleaned = value.strip()
    return cleaned or None


def _int(value: str) -> int | None:
    cleaned = value.strip().replace(",", "")
    return int(cleaned) if cleaned else None


def _float(value: str) -> float | None:
    cleaned = value.strip()
    return float(cleaned) if cleaned else None


def split_zip_name(
    zip_name: str | None, state2: str | None, state_fips: str
) -> tuple[str | None, str | None]:
    """Split "Moody, AL" into the postal name and the state abbreviation.

    :param zip_name: The cleaned ``ZIPName`` field.
    :param state2: The cleaned ``State2`` field, kept when there is no comma.
    :param state_fips: The row's state FIPS code, for truncated rows.
    :returns: ``(zip_name, state2)``.
    """
    if not zip_name or "," not in zip_name:
        return zip_name, state2
    name, _, tail = zip_name.rpartition(",")
    tail = tail.strip()
    if not tail:
        return name.strip() or None, None
    abbreviation = tail[:2]
    if (
        len(abbreviation) == 2
        and abbreviation.isascii()
        and abbreviation.isalpha()
        and abbreviation.isupper()
    ):
        return name.strip() or None, abbreviation
    return name.strip() or None, TRUNCATED_ROW_STATES.get(state_fips)


def read_dexter_rows(csv_path: Path) -> list[Row]:
    """Read and clean every data row of the Dexter extract.

    :param csv_path: Path to the latin-1 CSV.
    :returns: One cleaned row per (state, ZCTA), in ``COLUMNS`` order.
    """
    rows: list[Row] = []
    with csv_path.open(newline="", encoding="latin-1") as handle:
        reader = csv.reader(handle)
        next(reader)  # header
        next(reader)  # definitions row
        for record in reader:
            if len(record) < 11:
                continue
            state, zcta5 = _text(record[0]), _text(record[1])
            if state is None or zcta5 is None:
                continue
            zip_name, state2 = split_zip_name(_text(record[2]), _text(record[8]), state)
            rows.append(
                (
                    state,
                    zcta5,
                    zip_name,
                    _float(record[3]),
                    _text(record[4]),
                    _int(record[5]),
                    _int(record[6]),
                    _float(record[7]),
                    state2,
                    _text(record[9]),
                    _int(record[10]),
                )
            )
    return rows


def backfill_rows(connection: sqlite3.Connection, listed: set[str]) -> list[Row]:
    """Build rows for the mapped ZCTAs the extract doesn't list.

    :param connection: Connection with ``zcta_state_mapping`` and
        ``us_states`` loaded.
    :param listed: The ZCTAs the extract does list.
    :returns: One row per missing ZCTA.
    :raises ValueError: When a missing ZCTA spans several states, which the
        backfill rule doesn't cover.
    """
    by_zcta: dict[str, list[tuple[str, int | None, str | None]]] = {}
    for zcta5, state_fips, population, abbreviation in connection.execute(
        "SELECT m.zcta5, m.state_fips, m.population, s.state_abbr "
        "FROM zcta_state_mapping AS m "
        "LEFT JOIN us_states AS s ON s.state_fips = m.state_fips"
    ):
        if zcta5 not in listed:
            by_zcta.setdefault(zcta5, []).append((state_fips, population, abbreviation))
    rows: list[Row] = []
    for zcta5, pairs in sorted(by_zcta.items()):
        if len(pairs) != 1:
            raise ValueError(
                f"ZCTA {zcta5} is missing from the extract and spans states"
            )
        state_fips, population, abbreviation = pairs[0]
        rows.append(
            (
                state_fips,
                zcta5,
                None,
                None,
                None,
                population,
                population,
                100.0,
                abbreviation,
                None,
                None,
            )
        )
    return rows


def fill_zcta_population(connection: sqlite3.Connection, csv_path: Path) -> int:
    """Replace the rows of ``zcta_population``. The caller commits.

    :param connection: Connection at the schema head, with
        ``zcta_state_mapping`` and ``us_states`` filled.
    :param csv_path: Path to the Dexter extract.
    :returns: The number of rows inserted.
    """
    rows = read_dexter_rows(csv_path)
    rows += backfill_rows(connection, {row[1] for row in rows})
    connection.execute("DELETE FROM zcta_population")
    placeholders = ", ".join("?" for _ in COLUMNS)
    connection.executemany(
        f"INSERT INTO zcta_population ({', '.join(COLUMNS)}) "  # noqa: S608
        f"VALUES ({placeholders})",
        rows,
    )
    return len(rows)


def main() -> None:
    """Reload ``zcta_population`` and print the row count."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument("--csv", type=Path, default=DEXTER_CSV, help="Dexter extract")
    args = parser.parse_args()

    connection = sqlite3.connect(args.db)
    try:
        require_schema_head(connection)
        count = fill_zcta_population(connection, args.csv)
        connection.commit()
    except SchemaVersionError as error:
        sys.exit(str(error))
    finally:
        connection.close()
    print(f"loaded {count} zcta_population rows into {args.db}")


if __name__ == "__main__":
    main()
