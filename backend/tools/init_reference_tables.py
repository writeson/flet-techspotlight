"""Create the reference tables and state-filter view in the heatmap database.

Populates the runtime database (the ``database/heatmap_data.db`` file the
generator writes and the Flet app reads) with everything
``frontend/app/database.py``'s state-filtered queries need on top of the
``payments`` table:

- ``us_states`` — the 56 FIPS codes (50 states, DC, territories) with
  two-character abbreviations and names,
- ``zcta_state_mapping`` — one row per (ZCTA, state) pair with the ZCTA's
  2020 population, from the merged mapping CSV produced by the census
  relationship file + population data (see
  ``database/data_src/zcta_state_mapping_2020.csv``),
- ``v_payments_state`` — the view joining each payment to its mapped
  state, used by ``frontend/app/database.py``'s state-filtered summaries.

Every run drops and rebuilds these objects, so the script is idempotent.
It does not touch the ``payments`` table.

The ZCTA *boundary* polygons (``us_state_boundaries`` /
``zcta_boundaries``) used by the spatial lookups are separate and are
loaded by ``load_state_boundaries.py`` / ``load_zcta_boundaries.py``.

Usage (from the repo root):

    cd backend/tools
    uv sync
    uv run python init_reference_tables.py
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(
    os.environ.get("HEATMAP_DATA_DB", str(REPO_ROOT / "database" / "heatmap_data.db"))
)
DATA_SRC_DIR = REPO_ROOT / "database" / "data_src"
MAPPING_CSV = DATA_SRC_DIR / "zcta_state_mapping_2020.csv"
STATE_POPULATION_CSV = DATA_SRC_DIR / "state_population_2020.csv"

# FIPS -> (abbreviation, name) for all 56 codes that appear in the census
# data: 50 states, DC, and the territories.
US_STATES: dict[str, tuple[str, str]] = {
    "01": ("AL", "Alabama"),
    "02": ("AK", "Alaska"),
    "04": ("AZ", "Arizona"),
    "05": ("AR", "Arkansas"),
    "06": ("CA", "California"),
    "08": ("CO", "Colorado"),
    "09": ("CT", "Connecticut"),
    "10": ("DE", "Delaware"),
    "11": ("DC", "District of Columbia"),
    "12": ("FL", "Florida"),
    "13": ("GA", "Georgia"),
    "15": ("HI", "Hawaii"),
    "16": ("ID", "Idaho"),
    "17": ("IL", "Illinois"),
    "18": ("IN", "Indiana"),
    "19": ("IA", "Iowa"),
    "20": ("KS", "Kansas"),
    "21": ("KY", "Kentucky"),
    "22": ("LA", "Louisiana"),
    "23": ("ME", "Maine"),
    "24": ("MD", "Maryland"),
    "25": ("MA", "Massachusetts"),
    "26": ("MI", "Michigan"),
    "27": ("MN", "Minnesota"),
    "28": ("MS", "Mississippi"),
    "29": ("MO", "Missouri"),
    "30": ("MT", "Montana"),
    "31": ("NE", "Nebraska"),
    "32": ("NV", "Nevada"),
    "33": ("NH", "New Hampshire"),
    "34": ("NJ", "New Jersey"),
    "35": ("NM", "New Mexico"),
    "36": ("NY", "New York"),
    "37": ("NC", "North Carolina"),
    "38": ("ND", "North Dakota"),
    "39": ("OH", "Ohio"),
    "40": ("OK", "Oklahoma"),
    "41": ("OR", "Oregon"),
    "42": ("PA", "Pennsylvania"),
    "44": ("RI", "Rhode Island"),
    "45": ("SC", "South Carolina"),
    "46": ("SD", "South Dakota"),
    "47": ("TN", "Tennessee"),
    "48": ("TX", "Texas"),
    "49": ("UT", "Utah"),
    "50": ("VT", "Vermont"),
    "51": ("VA", "Virginia"),
    "53": ("WA", "Washington"),
    "54": ("WV", "West Virginia"),
    "55": ("WI", "Wisconsin"),
    "56": ("WY", "Wyoming"),
    "60": ("AS", "American Samoa"),
    "66": ("GU", "Guam"),
    "69": ("MP", "Northern Mariana Islands"),
    "72": ("PR", "Puerto Rico"),
    "78": ("VI", "U.S. Virgin Islands"),
}


def init_reference_tables(db_path: Path, data_src_dir: Path) -> dict[str, int]:
    """Create and populate the reference tables and the filter view.

    :param db_path: Path to the SQLite database.
    :param data_src_dir: Directory holding the census source CSVs.
    :returns: Row counts, keyed by table name.
    """
    connection = sqlite3.connect(db_path)
    try:
        # Drop order matters: the view depends on both tables.
        connection.executescript("""
            DROP VIEW IF EXISTS v_payments_state;
            DROP TABLE IF EXISTS us_states;
            DROP TABLE IF EXISTS zcta_state_mapping;

            CREATE TABLE us_states (
                state_fips TEXT PRIMARY KEY,
                state_abbr TEXT NOT NULL UNIQUE,
                state_name TEXT NOT NULL
            );

            CREATE TABLE zcta_state_mapping (
                zcta5 TEXT NOT NULL,
                population INTEGER,
                state_fips TEXT NOT NULL,
                pct_area REAL,
                is_dominant INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (zcta5, state_fips)
            );

            CREATE INDEX idx_zcta_state_mapping_state
                ON zcta_state_mapping(state_fips);
        """)

        connection.executemany(
            "INSERT INTO us_states VALUES (?,?,?)",
            [
                (fips, abbr, name)
                for fips, (abbr, name) in sorted(US_STATES.items())
            ],
        )

        mapping_csv = data_src_dir / "zcta_state_mapping_2020.csv"
        with mapping_csv.open(newline="", encoding="utf-8") as handle:
            connection.executemany(
                "INSERT INTO zcta_state_mapping "
                "(zcta5, population, state_fips, pct_area, is_dominant) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        row["zcta5"],
                        int(row["population"]) if row["population"] else None,
                        row["state_fips"],
                        float(row["pct_area"]) if row["pct_area"] else None,
                        int(row["is_dominant"]),
                    )
                    for row in csv.DictReader(handle)
                ],
            )

        # State names come from the census population CSV when it covers a
        # code (it lacks the smaller territories, which US_STATES provides).
        population_csv = data_src_dir / "state_population_2020.csv"
        with population_csv.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                fips = row["state_fips"]
                if fips in US_STATES:
                    connection.execute(
                        "UPDATE us_states SET state_name = ? WHERE state_fips = ?",
                        (row["state_name"], fips),
                    )

        connection.executescript("""
            CREATE VIEW v_payments_state AS
            SELECT p.id,
                   p.created_at,
                   p.amount_cents,
                   p.zipcode,
                   m.state_fips,
                   COALESCE(us.state_abbr, p.state) AS state_abbr,
                   COALESCE(us.state_name, p.state_name) AS state_name
            FROM payments AS p
            LEFT JOIN zcta_state_mapping AS m
                   ON m.zcta5 = p.zipcode AND m.is_dominant = 1
            LEFT JOIN us_states AS us
                   ON us.state_fips = m.state_fips;
        """)
        connection.commit()

        counts = {}
        for name in ("us_states", "zcta_state_mapping"):
            counts[name] = connection.execute(
                f"SELECT COUNT(*) FROM {name}"
            ).fetchone()[0]
        return counts
    finally:
        connection.close()


def main() -> None:
    """Create the reference tables in the database and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument(
        "--data-dir", type=Path, default=DATA_SRC_DIR, help="census source CSV directory"
    )
    args = parser.parse_args()

    counts = init_reference_tables(args.db, args.data_dir)
    print(f"initialised reference tables in {args.db}:")
    for name, count in counts.items():
        print(f"  {name}: {count} rows")
    print("  v_payments_state: view created")


if __name__ == "__main__":
    main()
