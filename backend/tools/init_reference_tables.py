"""Fill the census reference tables in the heatmap database.

Loads everything the generator, the merchant loader and
``frontend/app/database.py``'s state-filtered queries need on top of
``payments``, in dependency order and in one transaction:

1. ``us_states``: the 56 FIPS codes (50 states, DC, territories) with
   two-character abbreviations and names.
2. ``zcta_state_mapping``: one row per (ZCTA, state) pair with the ZCTA's
   2020 population, from the merged mapping CSV built from the census
   relationship file and population data
   (``database/data_src/zcta_state_mapping_2020.csv``).
3. ``zcta_population``: per-(state, ZCTA) population and names from the
   Dexter extract, via ``init_zcta_population.py``.
4. ``zcta_density``: land area (``AREALAND_ZCTA5_20`` from
   ``tab20_zcta520_county20_natl.txt``) and people per square mile for every
   populated ZCTA in the 50 states and DC, with its dominant state, its city
   (the postal name, else the census place name) and, when
   ``zcta_boundaries`` is loaded, its centroid.

The Alembic migrations in ``backend/migrations`` create these tables and the
``v_payments_state`` view; this script only replaces their rows, so it is
idempotent and a failed run leaves the previous data in place. It refuses
to run unless the database is at the schema head. It does not touch
``payments`` or ``merchants``.

Load the ZCTA boundaries (``load_zcta_boundaries.py``) first if you want
centroids in ``zcta_density``; otherwise they are NULL. The boundary
polygons themselves are loaded by ``load_state_boundaries.py`` and
``load_zcta_boundaries.py``.

Usage (from the repo root):

    cd backend/tools
    uv run python init_reference_tables.py
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import sys
from pathlib import Path

from heatmap_shared.db import DB_PATH
from heatmap_shared.schema import SchemaVersionError, require_schema_head
from init_zcta_population import DEXTER_CSV, fill_zcta_population

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_SRC_DIR = REPO_ROOT / "database" / "data_src"
MAPPING_CSV = DATA_SRC_DIR / "zcta_state_mapping_2020.csv"
STATE_POPULATION_CSV = DATA_SRC_DIR / "state_population_2020.csv"
LAND_AREA_FILE = DATA_SRC_DIR / "tab20_zcta520_county20_natl.txt"

SQUARE_METERS_PER_SQUARE_MILE = 2_589_988.110336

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


# The 50 states and DC; territory FIPS codes start at 60.
STATES_AND_DC: frozenset[str] = frozenset(f for f in US_STATES if int(f) < 60)

# Census place-type words at the end of a place name: "Leeds city",
# "Bethesda CDP", "Nashville-Davidson metropolitan government (balance)".
_PLACE_SUFFIX = re.compile(
    r"\s+(?:city|town|village|borough|CDP|municipality|(?:urban\s+)?county|township|"
    r"(?:unified|metro|metropolitan|consolidated) government)"
    r"(?:\s+\(balance\))?$",
    re.IGNORECASE,
)


def clean_place_name(place_name: str | None) -> str | None:
    """Turn a census place name into a plain city name.

    :param place_name: e.g. "Leeds city, AL".
    :returns: e.g. "Leeds", or None when nothing is left.
    """
    if not place_name:
        return None
    name = re.sub(r",\s*[A-Z]{2}$", "", place_name.strip())
    name = re.sub(r"\s+\(balance\)$", "", name)
    name = _PLACE_SUFFIX.sub("", name).strip()
    return name or None


def read_land_areas(path: Path) -> dict[str, int]:
    """Read each ZCTA's land area, in square meters.

    The relationship file has one row per ZCTA/county piece and repeats the
    ZCTA-wide area on each piece, so one value per ZCTA is kept. Rows for
    county pieces outside any ZCTA have a blank ZCTA and are skipped.

    :param path: The pipe-delimited ``tab20_zcta520_county20_natl.txt``.
    :returns: Land area by ZCTA.
    """
    areas: dict[str, int] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle, delimiter="|"):
            zcta5 = row["GEOID_ZCTA5_20"].strip()
            area = row["AREALAND_ZCTA5_20"].strip()
            if zcta5 and area:
                areas.setdefault(zcta5, int(area))
    return areas


def fill_us_states_and_mapping(
    connection: sqlite3.Connection, data_src_dir: Path
) -> None:
    """Replace the rows of ``us_states`` and ``zcta_state_mapping``."""
    connection.execute("DELETE FROM us_states")
    connection.execute("DELETE FROM zcta_state_mapping")
    names = {fips: name for fips, (_, name) in US_STATES.items()}
    # Prefer the census population CSV's state names where it covers a code
    # (it lacks the smaller territories, which US_STATES provides).
    with (data_src_dir / STATE_POPULATION_CSV.name).open(
        newline="", encoding="utf-8"
    ) as handle:
        for row in csv.DictReader(handle):
            if row["state_fips"] in names:
                names[row["state_fips"]] = row["state_name"]
    connection.executemany(
        "INSERT INTO us_states (state_fips, state_abbr, state_name) VALUES (?, ?, ?)",
        [(fips, abbr, names[fips]) for fips, (abbr, _) in sorted(US_STATES.items())],
    )

    with (data_src_dir / MAPPING_CSV.name).open(newline="", encoding="utf-8") as handle:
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


def fill_zcta_density(connection: sqlite3.Connection, land_area_path: Path) -> int:
    """Replace the rows of ``zcta_density``.

    Needs ``zcta_state_mapping`` and ``zcta_population`` filled. Keeps only
    ZCTAs in the 50 states and DC with a positive population and land area.

    :returns: The number of rows inserted.
    """
    areas = read_land_areas(land_area_path)
    cities: dict[tuple[str, str], str | None] = {
        (state, zcta5): zip_name or clean_place_name(place_name)
        for state, zcta5, zip_name, place_name in connection.execute(
            "SELECT state, zcta5, zip_name, place_name FROM zcta_population"
        )
    }
    centroids: dict[str, tuple[float, float]] = {}
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'zcta_boundaries'"
    ).fetchone():
        centroids = {
            zcta5: (lon, lat)
            for zcta5, lon, lat in connection.execute(
                "SELECT zcta5, centroid_lon, centroid_lat FROM zcta_boundaries"
            )
        }

    rows = []
    for zcta5, population, state_fips in connection.execute(
        "SELECT zcta5, population, state_fips FROM zcta_state_mapping "
        "WHERE is_dominant = 1"
    ):
        area_m2 = areas.get(zcta5, 0)
        if state_fips not in STATES_AND_DC or not population or area_m2 <= 0:
            continue
        area = area_m2 / SQUARE_METERS_PER_SQUARE_MILE
        lon, lat = centroids.get(zcta5, (None, None))
        rows.append(
            (
                zcta5,
                area,
                population,
                population / area,
                state_fips,
                cities.get((state_fips, zcta5)),
                lon,
                lat,
            )
        )
    connection.execute("DELETE FROM zcta_density")
    connection.executemany(
        "INSERT INTO zcta_density (zcta5, land_area_sq_mi, population, "
        "density_per_sq_mi, state_fips, city, centroid_lon, centroid_lat) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    return len(rows)


def init_reference_tables(
    db_path: Path, data_src_dir: Path, dexter_csv: Path = DEXTER_CSV
) -> dict[str, int]:
    """Fill every census reference table in one transaction.

    :param db_path: Path to the SQLite database, at the schema head.
    :param data_src_dir: Directory holding the census source files.
    :param dexter_csv: Path to the Dexter population extract.
    :returns: Row counts, keyed by table name.
    :raises SchemaVersionError: When the database is not at the schema head.
    """
    connection = sqlite3.connect(db_path)
    try:
        require_schema_head(connection)
        fill_us_states_and_mapping(connection, data_src_dir)
        fill_zcta_population(connection, dexter_csv)
        fill_zcta_density(connection, data_src_dir / LAND_AREA_FILE.name)
        connection.commit()
        return {
            name: connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]  # noqa: S608
            for name in (
                "us_states",
                "zcta_state_mapping",
                "zcta_population",
                "zcta_density",
            )
        }
    finally:
        connection.close()


def main() -> None:
    """Fill the reference tables and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DATA_SRC_DIR,
        help="census source file directory",
    )
    parser.add_argument(
        "--dexter-csv", type=Path, default=DEXTER_CSV, help="Dexter population extract"
    )
    args = parser.parse_args()

    try:
        counts = init_reference_tables(args.db, args.data_dir, args.dexter_csv)
    except SchemaVersionError as error:
        sys.exit(str(error))
    print(f"filled reference tables in {args.db}:")
    for name, count in counts.items():
        print(f"  {name}: {count} rows")


if __name__ == "__main__":
    main()
