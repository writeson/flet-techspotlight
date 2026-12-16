"""Verify data integrity of the zcta_population table in heatmap_data.db.

Round-trips ``database/data_src/dexter_2631286119_extract.csv`` against the
``zcta_population`` table imported from it, then runs sanity checks on the
imported population counts:

- every CSV data row was imported, and the (state, zcta5) key is unique,
- every field matches the cleaned CSV value (leading zeros kept, commas
  stripped from numbers, latin-1 place names decoded) after the
  zip_name/state2 split normalization ("Moody, AL" -> zip_name "Moody",
  state2 "AL"; split on the last comma, " (PO Boxes)" qualifiers dropped,
  blank tails NULL, and the four source-truncated rows corrected from
  the state FIPS column),
- zcta5 values are 5 digits and states are 2-digit FIPS codes,
- percentages sit in [0, 100],
- the state portion of a ZCTA's population never exceeds the ZCTA total,
- rows backfilled from the 2020 census (absent from the Dexter extract)
  match ``zcta_state_mapping`` (single-state ZCTA, population equal, 100%),
- ``pct_state`` roughly tracks ``100 * pop20_zcta_state / zip_tot_pop``
  (warning only -- the source computes the percentage against official
  census ZCTA totals, not the file's own ``zip_tot_pop`` column, and some
  rows omit it),
- the summed ZCTA totals and state portions agree with each other and are
  in the right ballpark for the 2020 US population,
- ``zcta_density`` (when the table exists) covers the populated ZCTAs of the
  50 states and DC, has positive areas and densities, and agrees with
  ``zcta_state_mapping`` on every ZCTA's population and dominant state.

The Dexter CSV is optional: when it is missing, the CSV round-trip checks
are skipped (with a warning) and the structural/mapping checks still run.
Pass ``--csv`` with a recovered copy to re-enable the full round-trip.

Usage (from the repo root):

    python3 backend/tools/verify_zcta_population.py
    python3 backend/tools/verify_zcta_population.py --db other.db
    python3 backend/tools/verify_zcta_population.py --csv recovered.csv
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from heatmap_shared.db import db_path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = db_path()
DEFAULT_CSV_PATH = REPO_ROOT / "database" / "data_src" / "dexter_2631286119_extract.csv"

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

# The source rounds percentages to one decimal place.
PCT_TOLERANCE = 0.05 + 1e-9

# FIPS -> abbreviation for the four rows whose zip_name is truncated in the
# source (state tail cut mid-field), where state2 is derived from the
# state column instead of the split (93042, 21746, 23891, 25185).
FIPS_TO_ABBREV = {"06": "CA", "24": "MD", "51": "VA", "54": "WV"}


@dataclass(frozen=True)
class Check:
    """One integrity check result.

    A failed check with ``warning=True`` reports a quirk of the source data
    rather than a broken import and does not fail the suite.
    """

    name: str
    passed: bool
    detail: str
    warning: bool = False


def _clean_int(value: str | None) -> int | None:
    """Clean a comma-formatted integer CSV field, or None if blank."""
    cleaned = (value or "").strip().replace(",", "")
    return int(cleaned) if cleaned else None


def _clean_float(value: str | None) -> float | None:
    """Clean a float CSV field, or None if blank."""
    cleaned = (value or "").strip()
    return float(cleaned) if cleaned else None


def _clean_text(value: str | None) -> str | None:
    """Clean a text CSV field, or None if blank."""
    cleaned = (value or "").strip()
    return cleaned or None


def _split_name_and_state(
    zip_name: str | None, state2: str | None, state_fips: str
) -> tuple[str | None, str | None]:
    """Apply the db's zip_name/state2 split to a CSV-derived row.

    Splits "Moody, AL" into ("Moody", "AL") on the last comma, stripping
    both parts. A " (PO Boxes)" qualifier after the abbreviation is kept
    out of ``state2`` (only the 2-char code survives); a blank tail becomes
    None; names without a comma are left untouched; and the four
    source-truncated rows fall back to the state FIPS column.

    :param zip_name: Cleaned CSV ``ZIPName`` value.
    :param state2: Cleaned CSV ``State2`` value (used only when no comma).
    :param state_fips: Cleaned CSV ``state`` value, for the truncated rows.
    :returns: The expected (zip_name, state2) pair.
    """
    if not zip_name or "," not in zip_name:
        return zip_name, state2
    name, _, tail = zip_name.rpartition(",")
    name = name.strip() or None
    tail = tail.strip()
    if not tail:
        return name, None
    head = tail[:2]
    if len(tail) >= 2 and head.isascii() and head.isalpha() and head.isupper():
        return name, head
    return name, FIPS_TO_ABBREV.get(state_fips)


def load_csv_rows(csv_path: Path) -> dict[tuple[str, str], tuple]:
    """Parse the source CSV with the import's exact cleaning rules.

    :param csv_path: Path to the Dexter extract CSV (latin-1 encoded; row 1
        is the header and row 2 a definitions line, both skipped).
    :returns: Map of (state, zcta5) to the cleaned 11-field row tuples.
    """
    with csv_path.open(newline="", encoding="latin-1") as handle:
        reader = csv.reader(handle)
        next(reader)  # header
        next(reader)  # definitions row
        rows = {}
        for row in reader:
            if len(row) < 11:
                continue
            state = _clean_text(row[0])
            zcta5 = _clean_text(row[1])
            if state is None or zcta5 is None:
                continue  # a row without a state/zcta5 key cannot be tracked
            name, state_abbrev = _split_name_and_state(
                _clean_text(row[2]), _clean_text(row[8]), state
            )
            rows[(state, zcta5)] = (
                state,
                zcta5,
                name,  # zip_name, split from "Name, ST"
                _clean_float(row[3]),  # pct_cbsa_type_20
                _clean_text(row[4]),  # place_name
                _clean_int(row[5]),  # pop20_zcta_state
                _clean_int(row[6]),  # zip_tot_pop
                _clean_float(row[7]),  # pct_state
                state_abbrev,  # state2, split from "Name, ST"
                _clean_text(row[9]),  # alt_zips
                _clean_int(row[10]),  # tot_pop_acs
            )
        return rows


def load_db_rows(db_path: Path) -> dict[tuple[str, str], tuple]:
    """Load the imported table keyed the same way as the CSV rows.

    :param db_path: Path to the SQLite database.
    :returns: Map of (state, zcta5) to row tuples in ``COLUMNS`` order.
    """
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.execute(
            f"SELECT {', '.join(COLUMNS)} FROM zcta_population"  # noqa: S608
        )
        return {(row[0], row[1]): tuple(row) for row in cursor.fetchall()}
    finally:
        connection.close()


def check_roundtrip(csv_rows: dict, db_rows: dict, db_path: Path) -> list[Check]:
    """Compare the imported table against the cleaned CSV row by row.

    Rows absent from the CSV are backfill (imported later from the 2020
    census via ``zcta_state_mapping``) and are validated against the
    mapping table instead of the CSV.

    :param csv_rows: Cleaned CSV rows keyed by (state, zcta5).
    :param db_rows: Imported table rows keyed by (state, zcta5).
    :param db_path: Path to the SQLite database holding ``zcta_state_mapping``.
    :returns: Checks for CSV coverage, key uniqueness, field equality, and
        backfill-row consistency.
    """
    checks = []
    missing = csv_rows.keys() - db_rows.keys()
    extra = db_rows.keys() - csv_rows.keys()
    checks.append(
        Check(
            name="all_csv_rows_imported",
            passed=not missing,
            detail=f"{len(db_rows)} table rows vs {len(csv_rows)} CSV data rows "
            f"({len(extra)} backfilled)",
        )
    )

    connection = sqlite3.connect(db_path)
    try:
        total, distinct_keys = connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT state || '|' || zcta5) "
            "FROM zcta_population"
        ).fetchone()
        mapping_pairs: dict[str, list[tuple[str, int | None]]] = {}
        for zcta5, state_fips, population in connection.execute(
            "SELECT zcta5, state_fips, population FROM zcta_state_mapping"
        ):
            mapping_pairs.setdefault(zcta5, []).append((state_fips, population))
    finally:
        connection.close()
    checks.append(
        Check(
            name="primary_key_unique",
            passed=total == distinct_keys,
            detail=f"{distinct_keys} distinct (state, zcta5) keys in {total} rows",
        )
    )

    mismatched = {
        key for key in csv_rows.keys() & db_rows.keys() if csv_rows[key] != db_rows[key]
    }
    checks.append(
        Check(
            name="all_fields_roundtrip",
            passed=not mismatched and not missing,
            detail=(
                f"{len(mismatched)} mismatched, {len(missing)} missing, "
                f"{len(extra)} backfilled rows"
                + (f"; first mismatch: {sorted(mismatched)[0]}" if mismatched else "")
            ),
        )
    )

    # Backfill rows: absent from the Dexter CSV, imported from the 2020
    # census via zcta_state_mapping. Each must be a single-state ZCTA whose
    # population matches the mapping, with portion == total and 100%.
    idx = {name: i for i, name in enumerate(COLUMNS)}
    bad_backfill = []
    for key in extra:
        row = db_rows[key]
        zcta5, state = key[1], key[0]
        pairs = mapping_pairs.get(zcta5, [])
        valid = (
            len(pairs) == 1
            and pairs[0][0] == state
            and row[idx["pop20_zcta_state"]] == pairs[0][1]
            and row[idx["zip_tot_pop"]] == pairs[0][1]
            and row[idx["pct_state"]] == 100.0
        )
        if not valid:
            bad_backfill.append(key)
    checks.append(
        Check(
            name="backfill_rows_match_mapping",
            passed=not bad_backfill,
            detail=f"{len(extra)} backfilled rows checked against "
            f"zcta_state_mapping ({len(bad_backfill)} inconsistent)"
            + (f"; e.g. {bad_backfill[0]}" if bad_backfill else ""),
        )
    )
    return checks


def check_population_sanity(db_rows: dict) -> list[Check]:
    """Run consistency and range checks on the imported population counts.

    :param db_rows: Imported table rows keyed by (state, zcta5).
    :returns: Checks for code formats, percentage ranges, state-portion vs
        ZCTA-total consistency, recomputed ``pct_state``, and aggregates.
    """
    checks = []
    rows = list(db_rows.values())
    indices = {name: i for i, name in enumerate(COLUMNS)}

    bad_zcta = [r for r in rows if not (len(r[1]) == 5 and r[1].isdigit())]
    bad_state = [r for r in rows if not (len(r[0]) == 2 and r[0].isdigit())]
    checks.append(
        Check(
            name="zcta5_is_five_digits",
            passed=not bad_zcta,
            detail=f"{len(bad_zcta)} malformed zcta5"
            + (f"; e.g. {bad_zcta[0][1]!r}" if bad_zcta else ""),
        )
    )
    checks.append(
        Check(
            name="state_is_two_digit_fips",
            passed=not bad_state,
            detail=f"{len(bad_state)} malformed state codes"
            + (f"; e.g. {bad_state[0][0]!r}" if bad_state else ""),
        )
    )

    pct_types, pct_states = indices["pct_cbsa_type_20"], indices["pct_state"]
    bad_pcts = [
        r
        for r in rows
        if not all(
            pct is None or 0.0 <= pct <= 100.0 for pct in (r[pct_types], r[pct_states])
        )
    ]
    checks.append(
        Check(
            name="percentages_within_0_100",
            passed=not bad_pcts,
            detail=f"{len(bad_pcts)} rows with out-of-range percentages",
        )
    )

    pop_state, pop_total = indices["pop20_zcta_state"], indices["zip_tot_pop"]
    overstated = [
        r
        for r in rows
        if r[pop_state] is not None
        and r[pop_total] is not None
        and r[pop_state] > r[pop_total]
    ]
    checks.append(
        Check(
            name="state_portion_le_total_pop",
            passed=not overstated,
            detail=f"{len(overstated)} rows where the state portion exceeds "
            f"the ZCTA total" + (f"; e.g. {overstated[0][1]}" if overstated else ""),
        )
    )

    pct_col = indices["pct_state"]
    inconsistent = []
    for r in rows:
        portion, total, pct = r[pop_state], r[pop_total], r[pct_col]
        if portion is None or total is None or total <= 0:
            continue
        expected = 100.0 * portion / total
        if pct is None or abs(pct - expected) > PCT_TOLERANCE:
            inconsistent.append(r)
    # The source derives pct_state from official census ZCTA totals, which
    # can differ from the file's own zip_tot_pop column (and some rows omit
    # the percentage), so deviations here flag source quirks, not import
    # corruption -- hence warning=True.
    checks.append(
        Check(
            name="pct_state_matches_population_share",
            passed=not inconsistent,
            warning=True,
            detail=f"{len(inconsistent)} rows where pct_state disagrees with "
            f"100 * pop20_zcta_state / zip_tot_pop"
            + (f"; e.g. {inconsistent[0][1]}" if inconsistent else ""),
        )
    )

    sum_total = sum(r[pop_total] for r in rows if r[pop_total] is not None)
    sum_portion = sum(r[pop_state] for r in rows if r[pop_state] is not None)
    checks.append(
        Check(
            name="state_portions_sum_to_zcta_totals",
            passed=abs(sum_portion - sum_total) <= 0.001 * sum_total,
            detail=f"sum pop20_zcta_state={sum_portion:,} vs "
            f"sum zip_tot_pop={sum_total:,} "
            f"({100.0 * (sum_total - sum_portion) / sum_total:.3f}% gap)",
        )
    )
    # The 2020 census counted ~331.4M people in the US; ZCTA totals should
    # land near that (some rows ship without a population and territories
    # may be absent, so allow a wide band).
    checks.append(
        Check(
            name="total_population_in_ballpark",
            passed=250_000_000 <= sum_total <= 340_000_000,
            detail=f"sum zip_tot_pop={sum_total:,} (2020 US census: 331,449,281)",
        )
    )
    return checks


def check_density(db_path: Path) -> list[Check]:
    """Check ``zcta_density`` against ``zcta_state_mapping``.

    :param db_path: Path to the SQLite database.
    :returns: Checks for coverage, positive values and agreement with the
        mapping; an empty list when the table doesn't exist.
    """
    connection = sqlite3.connect(db_path)
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'zcta_density'"
        ).fetchone()
        if not exists:
            return []
        # Populated ZCTAs whose dominant state is one of the 50 states or DC
        # (territory FIPS codes start at 60).
        expected = connection.execute(
            "SELECT COUNT(*) FROM zcta_state_mapping "
            "WHERE is_dominant = 1 AND population > 0 AND CAST(state_fips AS INTEGER) < 60"
        ).fetchone()[0]
        rows, bad_values = connection.execute(
            "SELECT COUNT(*), "
            "SUM(land_area_sq_mi <= 0 OR density_per_sq_mi <= 0 OR population <= 0) "
            "FROM zcta_density"
        ).fetchone()
        disagreeing = connection.execute(
            "SELECT COUNT(*) FROM zcta_density AS d "
            "LEFT JOIN zcta_state_mapping AS m "
            "  ON m.zcta5 = d.zcta5 AND m.is_dominant = 1 "
            "WHERE m.zcta5 IS NULL OR m.population != d.population "
            "   OR m.state_fips != d.state_fips "
            "   OR ABS(d.density_per_sq_mi * d.land_area_sq_mi - d.population) > 0.01"
        ).fetchone()[0]
    finally:
        connection.close()
    # A few populated ZCTAs have no land area (water-only) and are excluded.
    return [
        Check(
            name="density_covers_populated_zctas",
            passed=0 <= expected - rows <= 0.01 * expected,
            detail=f"{rows} zcta_density rows for {expected} populated ZCTAs "
            f"in the 50 states and DC ({expected - rows} without land area)",
        ),
        Check(
            name="density_values_positive",
            passed=not bad_values,
            detail=f"{bad_values or 0} rows with a non-positive area, density "
            f"or population",
        ),
        Check(
            name="density_matches_mapping",
            passed=not disagreeing,
            detail=f"{disagreeing} rows whose population, state or density "
            f"disagrees with zcta_state_mapping",
        ),
    ]


def verify(db_path: Path, csv_path: Path) -> list[Check]:
    """Run all integrity checks against the imported table.

    :param db_path: Path to the SQLite database.
    :param csv_path: Path to the source CSV extract.
    :returns: Every check that was run, in order.
    """
    connection = sqlite3.connect(db_path)
    try:
        present = {
            row[1] for row in connection.execute("PRAGMA table_info(zcta_population)")
        }
    finally:
        connection.close()
    missing_columns = set(COLUMNS) - present
    schema_check = Check(
        name="schema_columns_present",
        passed=not missing_columns,
        detail=f"missing columns: {sorted(missing_columns)}"
        if missing_columns
        else f"all {len(COLUMNS)} expected columns present",
    )

    db_rows = load_db_rows(db_path)
    checks = [schema_check]
    if csv_path.exists():
        checks += check_roundtrip(load_csv_rows(csv_path), db_rows, db_path)
    else:
        checks.append(
            Check(
                name="csv_roundtrip",
                passed=True,
                warning=True,
                detail=f"source CSV not found at {csv_path}; "
                f"round-trip checks skipped",
            )
        )
    return checks + check_population_sanity(db_rows) + check_density(db_path)


def main() -> None:
    """Run the checks, print a PASS/FAIL line per check, exit 1 on failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH, help="database path"
    )
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH, help="source CSV")
    args = parser.parse_args()

    checks = verify(args.db, args.csv)
    for check in checks:
        marker = "PASS" if check.passed else "WARN" if check.warning else "FAIL"
        print(f"{marker}  {check.name}: {check.detail}")
    failed = sum(not check.passed and not check.warning for check in checks)
    print(
        f"\n{len(checks) - failed}/{len(checks)} checks passed"
        + (f" ({failed} failed)" if failed else "")
    )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
