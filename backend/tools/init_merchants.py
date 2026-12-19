"""Generate the synthetic medical merchants that receive payments.

Fills the ``merchants`` table (created by the Alembic migrations) with
medical practices placed in real ZCTAs, weighted toward dense areas:

- **Aspen Dental locations** (``--aspen``, default 600 of 40000). ZCTAs at or
  above the national 75th percentile of density are eligible. Every state
  (and DC) gets at least one location, and the rest are shared out in
  proportion to each state's population living in eligible ZCTAs. A state
  with no eligible ZCTA uses its own densest quarter instead. Within a state,
  ZCTAs are picked without replacement with weight
  ``population * sqrt(density)``. Each is named "Aspen Dental - {city}"; a
  second location in the same city adds its zip code
  ("Aspen Dental - San Francisco 94110").
- **Independent practices** (the rest): first one in **every** populated
  ZCTA, so every zip code on the map can have payments, then the remainder
  by sampling ZCTAs nationally with weight ``population * density **
  ALPHA``, so cities still get more. (``--no-every-zcta`` skips the one
  per ZCTA and samples them all.) Names combine
  Faker last names with specialty templates, such as "Whitfield Family
  Dentistry" or "Plano Pediatrics", and are unique.

City, state and zip always come from the chosen ZCTA (``zcta_density``);
only the street address comes from Faker, so the address and the map agree.
A ZCTA without a city name (about 700, mostly rural) borrows the city of
the nearest ZCTA in its state that has one, by centroid, or else the
state's most populous city. ``activity_weight`` is a relative
practice size: lognormal, so most practices are small and a few are busy,
scaled per specialty. The generator uses it to choose which merchants get
payments.

The output is repeatable: the same ``--seed`` gives the same merchants.

The loader refuses to run when ``merchants`` already has rows.
``--replace`` deletes the existing merchants and, because every payment
references a merchant, all payments too.

Usage (from the repo root, after ``init_reference_tables.py``):

    cd backend/tools
    uv run python init_merchants.py --count 40000 --aspen 600 --seed 42
"""

from __future__ import annotations

import argparse
import math
import random
import sqlite3
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from faker import Faker
from faker.providers import BaseProvider
from heatmap_shared.db import DB_PATH
from heatmap_shared.schema import SchemaVersionError, require_schema_head

# Enough for one independent practice in each of the ~33,500 populated
# ZCTAs plus Aspen Dental, with the rest weighted toward cities.
DEFAULT_COUNT = 40000
DEFAULT_ASPEN = 600
DEFAULT_SEED = 42

ASPEN_BRAND = "Aspen Dental"
ASPEN_DENSITY_PERCENTILE = 0.75
# Chain locations are busier than a typical independent practice.
ASPEN_ACTIVITY_SCALE = 1.5

# Exponent on density when placing independents: population * density**ALPHA.
# 0 places by population alone; 1 strongly favors small urban ZCTAs.
ALPHA = 0.5
ACTIVITY_SIGMA = 0.75
MAX_NAME_ATTEMPTS = 100


@dataclass(frozen=True)
class Specialty:
    """A kind of medical practice.

    ``weight`` is its share of independent practices, ``activity_scale``
    multiplies its practices' ``activity_weight``, and ``templates`` are
    name patterns with ``{last}``, ``{last2}``, ``{place}``, ``{nature}`` and
    ``{adjective}`` slots.
    """

    weight: float
    activity_scale: float
    templates: tuple[str, ...]


SPECIALTIES: dict[str, Specialty] = {
    "dental": Specialty(
        0.28,
        1.0,
        (
            "{last} Family Dentistry",
            "{adjective} Smiles Dental",
            "{place} Dental Care",
            "{last} & {last2} Dental Group",
        ),
    ),
    "orthodontics": Specialty(
        0.07,
        0.8,
        ("{last} & {last2} Orthodontics", "{place} Orthodontics"),
    ),
    "pediatrics": Specialty(
        0.10,
        1.1,
        ("{place} Pediatrics", "{last} Pediatric Associates"),
    ),
    "dermatology": Specialty(
        0.07,
        0.9,
        ("{place} Dermatology Associates", "{last} Dermatology"),
    ),
    "optometry": Specialty(
        0.08,
        0.8,
        ("{last} Eye Care", "{place} Vision Center"),
    ),
    "urgent care": Specialty(
        0.10,
        1.6,
        (
            "{place} Urgent Care",
            "{adjective} Urgent Care",
            "{place} Immediate Care",
            "{last} Walk-In Clinic",
            "{adjective} {nature} Urgent Care",
        ),
    ),
    "physical therapy": Specialty(
        0.08,
        0.9,
        ("{last} Physical Therapy", "{place} Sports & Spine Therapy"),
    ),
    "women's health": Specialty(
        0.06,
        1.0,
        ("{place} Women's Health", "{last} OB/GYN Associates"),
    ),
    "chiropractic": Specialty(
        0.07,
        0.7,
        ("{last} Chiropractic", "{place} Chiropractic Center"),
    ),
    "family medicine": Specialty(
        0.09,
        1.2,
        ("{place} Family Medicine", "{last} Family Practice"),
    ),
}

# {nature}, and {place} when it doesn't use the city.
NATURE_WORDS = (
    "Cedar",
    "Riverside",
    "Summit",
    "Lakeside",
    "Willow",
    "Oakwood",
    "Meadow",
    "Harbor",
    "Pinecrest",
    "Stonebridge",
    "Maple",
    "Birchwood",
    "Clearwater",
    "Highland",
    "Valley",
    "Brookside",
)
ADJECTIVES = (
    "Bright",
    "Gentle",
    "Happy",
    "Healthy",
    "Sunrise",
    "Evergreen",
    "Radiant",
    "Caring",
    "Modern",
    "Premier",
    "Hometown",
    "Family",
)


class MedicalPracticeProvider(BaseProvider):
    """A Faker provider for medical practice names."""

    def practice_name(self, specialty: str, city: str) -> str:
        """Return a practice name for a specialty.

        :param specialty: A key of ``SPECIALTIES``.
        :param city: The practice's city, used for ``{place}`` half the time;
            otherwise a nature word stands in.
        """
        template = self.random_element(SPECIALTIES[specialty].templates)
        place = city if self.generator.random.random() < 0.5 else None
        return template.format(
            last=self.generator.last_name(),
            last2=self.generator.last_name(),
            place=place or self.random_element(NATURE_WORDS),
            nature=self.random_element(NATURE_WORDS),
            adjective=self.random_element(ADJECTIVES),
        )


@dataclass(frozen=True)
class Zcta:
    """A ZCTA a merchant can be placed in."""

    zcta5: str
    state_fips: str
    population: int
    density: float
    city: str


@dataclass(frozen=True)
class StateRef:
    """A state's abbreviation and name."""

    abbr: str
    name: str


def load_zctas(connection: sqlite3.Connection) -> list[Zcta]:
    """Read every populated ZCTA, with a city name for each.

    ZCTAs without a city borrow the nearest named one in their state (by
    centroid), or the state's most populous named ZCTA's city when there
    are no centroids. A ZCTA whose state has no named ZCTA is skipped.
    """
    rows = connection.execute(
        "SELECT zcta5, state_fips, population, density_per_sq_mi, city, "
        "centroid_lon, centroid_lat FROM zcta_density ORDER BY zcta5"
    ).fetchall()
    named: dict[str, list[tuple]] = defaultdict(list)
    for row in rows:
        if row[4] is not None:
            named[row[1]].append(row)
    zctas = []
    for zcta5, state, population, density, city, lon, lat in rows:
        if city is None:
            city = _nearest_city(named.get(state, []), lon, lat)
            if city is None:
                continue
        zctas.append(Zcta(zcta5, state, population, density, city))
    return zctas


def _nearest_city(candidates: list[tuple], lon: float | None, lat: float | None):
    """The city of the nearest candidate row, or of the most populous one."""
    if not candidates:
        return None
    located = [c for c in candidates if c[5] is not None and c[6] is not None]
    if lon is None or lat is None or not located:
        return max(candidates, key=lambda c: c[2])[4]
    scale = math.cos(math.radians(lat))  # degrees of longitude shrink north
    return min(located, key=lambda c: ((c[5] - lon) * scale) ** 2 + (c[6] - lat) ** 2)[
        4
    ]


def load_states(connection: sqlite3.Connection) -> dict[str, StateRef]:
    """Read ``us_states`` keyed by FIPS code."""
    return {
        fips: StateRef(abbr, name)
        for fips, abbr, name in connection.execute(
            "SELECT state_fips, state_abbr, state_name FROM us_states"
        )
    }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def _weighted_sample(
    rng: random.Random, items: list[Zcta], weights: list[float], k: int
) -> list[Zcta]:
    """Pick ``k`` items without replacement, proportional to their weights.

    Uses Efraimidis-Spirakis keys (``u ** (1 / w)``). When ``k`` exceeds the
    number of items, the order repeats, so some items are picked twice.
    """
    keyed = sorted(
        zip(items, weights, strict=True),
        key=lambda pair: rng.random() ** (1.0 / pair[1]) if pair[1] > 0 else 0.0,
        reverse=True,
    )
    ordered = [item for item, _ in keyed]
    return [ordered[i % len(ordered)] for i in range(k)]


def allocate_aspen(zctas: list[Zcta], total: int) -> dict[str, int]:
    """Share Aspen Dental locations out across states.

    Every state with a ZCTA gets one (when ``total`` allows), and the rest go
    in proportion to each state's population living in eligible
    (above-percentile density) ZCTAs, by largest remainder.

    :param zctas: Candidate ZCTAs.
    :param total: Number of Aspen Dental locations.
    :returns: Locations per state FIPS code.
    """
    threshold = _percentile([z.density for z in zctas], ASPEN_DENSITY_PERCENTILE)
    dense_population: dict[str, float] = {}
    for zcta in zctas:
        dense_population.setdefault(zcta.state_fips, 0.0)
        if zcta.density >= threshold:
            dense_population[zcta.state_fips] += zcta.population
    states = sorted(dense_population)
    if total < len(states):
        # Not enough for one per state: give them to the largest dense
        # populations.
        ranked = sorted(states, key=lambda s: dense_population[s], reverse=True)
        return {state: 1 for state in ranked[:total]}

    allocation = {state: 1 for state in states}
    remaining = total - len(states)
    pool = sum(dense_population.values()) or 1.0
    shares = {s: remaining * dense_population[s] / pool for s in states}
    for state in states:
        allocation[state] += int(shares[state])
    leftover = remaining - sum(int(share) for share in shares.values())
    by_remainder = sorted(
        states, key=lambda s: shares[s] - int(shares[s]), reverse=True
    )
    for state in by_remainder[:leftover]:
        allocation[state] += 1
    return allocation


def place_aspen(rng: random.Random, zctas: list[Zcta], total: int) -> list[Zcta]:
    """Choose a ZCTA for each Aspen Dental location."""
    threshold = _percentile([z.density for z in zctas], ASPEN_DENSITY_PERCENTILE)
    by_state: dict[str, list[Zcta]] = defaultdict(list)
    for zcta in zctas:
        by_state[zcta.state_fips].append(zcta)

    placed: list[Zcta] = []
    for state, count in sorted(allocate_aspen(zctas, total).items()):
        candidates = [z for z in by_state[state] if z.density >= threshold]
        if not candidates:
            # No nationally dense ZCTA here: use the state's densest quarter.
            local = by_state[state]
            local_threshold = _percentile(
                [z.density for z in local], ASPEN_DENSITY_PERCENTILE
            )
            candidates = [z for z in local if z.density >= local_threshold]
        weights = [z.population * math.sqrt(z.density) for z in candidates]
        placed += _weighted_sample(rng, candidates, weights, count)
    return placed


def generate_merchants(
    zctas: list[Zcta],
    states: dict[str, StateRef],
    *,
    count: int = DEFAULT_COUNT,
    aspen: int = DEFAULT_ASPEN,
    seed: int = DEFAULT_SEED,
    created_at: int | None = None,
    every_zcta: bool = True,
) -> list[dict]:
    """Generate merchant rows, ready to insert.

    :param zctas: Candidate ZCTAs (with cities).
    :param states: ``us_states`` keyed by FIPS code.
    :param count: Total merchants.
    :param aspen: How many of them are Aspen Dental locations.
    :param seed: Seed for Faker and for all sampling.
    :param created_at: Epoch timestamp for every row; defaults to now.
    :param every_zcta: Put one independent practice in every ZCTA before
        sampling the rest.
    :returns: One dict per merchant, in ``merchants`` column names.
    :raises ValueError: When the arguments or the candidates can't work.
    """
    if not 0 <= aspen <= count:
        raise ValueError(f"--aspen must be between 0 and --count ({count})")
    if not zctas:
        raise ValueError("no candidate ZCTAs: run init_reference_tables.py first")
    if every_zcta and count - aspen < len(zctas):
        raise ValueError(
            f"--count must be at least --aspen + {len(zctas)} (one independent "
            "practice per ZCTA), or pass --no-every-zcta"
        )
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)
    fake.add_provider(MedicalPracticeProvider)
    created_at = int(time.time()) if created_at is None else created_at

    names: set[str] = set()
    rows: list[dict] = []

    def add(zcta: Zcta, name: str, brand: str | None, specialty: str, scale: float):
        names.add(name)
        state = states[zcta.state_fips]
        rows.append(
            {
                "name": name,
                "brand": brand,
                "specialty": specialty,
                "street_address": fake.street_address(),
                "city": zcta.city,
                "state": state.abbr,
                "state_name": state.name,
                "zipcode": zcta.zcta5,
                "activity_weight": scale * rng.lognormvariate(0.0, ACTIVITY_SIGMA),
                "created_at": created_at,
            }
        )

    for zcta in place_aspen(rng, zctas, aspen):
        name = f"{ASPEN_BRAND} - {zcta.city}"
        if name in names:
            name = f"{name} {zcta.zcta5}"
        suffix = 2
        base = name
        while name in names:
            name = f"{base} #{suffix}"
            suffix += 1
        add(zcta, name, ASPEN_BRAND, "dental", ASPEN_ACTIVITY_SCALE)

    weights = [z.population * z.density**ALPHA for z in zctas]
    specialties = list(SPECIALTIES)
    specialty_weights = [SPECIALTIES[s].weight for s in specialties]
    independents = list(zctas) if every_zcta else []
    independents += rng.choices(
        zctas, weights=weights, k=count - aspen - len(independents)
    )
    for zcta in independents:
        specialty = rng.choices(specialties, weights=specialty_weights)[0]
        for _ in range(MAX_NAME_ATTEMPTS):
            name = fake.practice_name(specialty, zcta.city)
            if name not in names:
                break
        else:
            # With tens of thousands of practices a specialty's templates
            # can run out: tell them apart by place, as chains do.
            name = f"{name} - {zcta.city}"
            if name in names:
                name = f"{name} {zcta.zcta5}"
            suffix = 2
            base = name
            while name in names:
                name = f"{base} #{suffix}"
                suffix += 1
        add(zcta, name, None, specialty, SPECIALTIES[specialty].activity_scale)
    return rows


def insert_merchants(
    connection: sqlite3.Connection, rows: list[dict], *, replace: bool
) -> None:
    """Insert merchant rows. The caller commits.

    :raises ValueError: When merchants exist and ``replace`` is false.
    """
    existing = connection.execute("SELECT COUNT(*) FROM merchants").fetchone()[0]
    if existing and not replace:
        raise ValueError(
            f"merchants already has {existing} rows; pass --replace to delete "
            "them (and every payment) and generate new ones"
        )
    connection.execute("DELETE FROM payments")
    connection.execute("DELETE FROM merchants")
    columns = list(rows[0]) if rows else []
    connection.executemany(
        f"INSERT INTO merchants ({', '.join(columns)}) "  # noqa: S608
        f"VALUES ({', '.join(':' + c for c in columns)})",
        rows,
    )


def main() -> None:
    """Generate merchants and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH, help="database path")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--aspen", type=int, default=DEFAULT_ASPEN)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--no-every-zcta",
        dest="every_zcta",
        action="store_false",
        help="don't put a practice in every ZCTA; sample them all by weight",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="delete existing merchants and ALL payments first",
    )
    args = parser.parse_args()

    connection = sqlite3.connect(args.db)
    try:
        require_schema_head(connection)
        rows = generate_merchants(
            load_zctas(connection),
            load_states(connection),
            count=args.count,
            aspen=args.aspen,
            seed=args.seed,
            every_zcta=args.every_zcta,
        )
        insert_merchants(connection, rows, replace=args.replace)
        connection.commit()
    except (SchemaVersionError, ValueError) as error:
        sys.exit(str(error))
    finally:
        connection.close()

    aspen_states = len({r["state"] for r in rows if r["brand"] == ASPEN_BRAND})
    zips = len({r["zipcode"] for r in rows})
    print(
        f"inserted {len(rows)} merchants in {zips} zip codes into {args.db} "
        f"({args.aspen} {ASPEN_BRAND} locations in {aspen_states} states)"
    )


if __name__ == "__main__":
    main()
