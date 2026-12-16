"""Merchant generation: names, placement and repeatability."""

from __future__ import annotations

import sqlite3
import statistics

import pytest
from init_merchants import (
    ASPEN_BRAND,
    SPECIALTIES,
    generate_merchants,
    insert_merchants,
    load_states,
    load_zctas,
)

MEDICAL_WORDS = (
    "Dent",
    "Smiles",
    "Orthodontics",
    "Pediatric",
    "Dermatology",
    "Eye",
    "Vision",
    "Urgent",
    "Immediate",
    "Clinic",
    "Therapy",
    "Women's Health",
    "OB/GYN",
    "Chiropractic",
    "Family Medicine",
    "Family Practice",
)


@pytest.fixture
def inputs(reference_db):
    connection = sqlite3.connect(reference_db)
    try:
        return load_zctas(connection), load_states(connection)
    finally:
        connection.close()


def _generate(inputs, **kwargs):
    zctas, states = inputs
    options = {"count": 300, "aspen": 45, "seed": 42, "created_at": 0} | kwargs
    return generate_merchants(zctas, states, **options)


def test_counts_and_unique_names(inputs):
    rows = _generate(inputs)
    assert len(rows) == 300
    assert sum(row["brand"] == ASPEN_BRAND for row in rows) == 45
    assert len({row["name"] for row in rows}) == 300


def test_names_are_medical(inputs):
    for row in _generate(inputs):
        if row["brand"] is None:
            assert any(word in row["name"] for word in MEDICAL_WORDS), row["name"]
            assert row["specialty"] in SPECIALTIES


def test_same_seed_same_merchants(inputs):
    assert _generate(inputs) == _generate(inputs)
    assert _generate(inputs) != _generate(inputs, seed=43)


def test_aspen_names_end_with_their_city(inputs):
    for row in _generate(inputs):
        if row["brand"] == ASPEN_BRAND:
            assert row["name"].startswith(f"{ASPEN_BRAND} - {row['city']}")
            assert row["specialty"] == "dental"


def test_aspen_in_every_state_and_in_dense_areas(inputs):
    zctas, _ = inputs
    rows = _generate(inputs)
    aspen = [row for row in rows if row["brand"] == ASPEN_BRAND]
    assert {row["state"] for row in aspen} == {"CA", "NY", "WY"}
    density = {z.zcta5: z.density for z in zctas}
    median = statistics.median(density.values())
    assert statistics.mean(density[row["zipcode"]] for row in aspen) > median


def test_location_fields_come_from_the_zcta(inputs):
    zctas, states = inputs
    by_zip = {z.zcta5: z for z in zctas}
    abbr = {fips: s.abbr for fips, s in states.items()}
    for row in _generate(inputs):
        zcta = by_zip[row["zipcode"]]
        assert row["city"] == zcta.city
        assert row["state"] == abbr[zcta.state_fips]
        assert row["activity_weight"] > 0


def test_aspen_must_not_exceed_count(inputs):
    with pytest.raises(ValueError):
        _generate(inputs, count=10, aspen=11)


def test_insert_refuses_existing_merchants_without_replace(reference_db, inputs):
    rows = _generate(inputs)
    connection = sqlite3.connect(reference_db)
    try:
        insert_merchants(connection, rows, replace=False)
        with pytest.raises(ValueError, match="--replace"):
            insert_merchants(connection, rows, replace=False)
        insert_merchants(connection, rows, replace=True)
        assert connection.execute("SELECT COUNT(*) FROM merchants").fetchone()[0] == 300
    finally:
        connection.close()
