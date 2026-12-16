"""Pure helpers of the census loaders (the census files aren't in CI)."""

from __future__ import annotations

import pytest
from init_reference_tables import clean_place_name
from init_zcta_population import split_zip_name


@pytest.mark.parametrize(
    ("place", "city"),
    [
        ("Leeds city, AL", "Leeds"),
        ("Bethesda CDP, MD", "Bethesda"),
        ("Lexington-Fayette urban county, KY", "Lexington-Fayette"),
        (
            "Nashville-Davidson metropolitan government (balance), TN",
            "Nashville-Davidson",
        ),
        ("Princeton", "Princeton"),
        (None, None),
    ],
)
def test_clean_place_name(place, city):
    assert clean_place_name(place) == city


@pytest.mark.parametrize(
    ("zip_name", "state2", "fips", "expected"),
    [
        ("Moody, AL", None, "01", ("Moody", "AL")),
        ("Fort Lee, NJ (PO Boxes)", None, "34", ("Fort Lee", "NJ")),
        ("Easton, North Easton, MA", None, "25", ("Easton, North Easton", "MA")),
        ("Sussex Correctional Facility, Waverly, V", None, "51",
         ("Sussex Correctional Facility, Waverly", "VA")),
        ("Somewhere,", None, "01", ("Somewhere", None)),
        ("No Comma", "TX", "48", ("No Comma", "TX")),
    ],
)  # fmt: skip
def test_split_zip_name(zip_name, state2, fips, expected):
    assert split_zip_name(zip_name, state2, fips) == expected
