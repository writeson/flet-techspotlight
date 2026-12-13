# Backend Implementation Plan: Merchants and Density-Weighted Payments

Status: **draft, awaiting answers to the questions at the end**.

This plan updates the payments generator (`backend/app/main.py`) and the
reference-data tooling (`backend/tools/`) to:

1. Run the batch loop every **10 seconds** (currently 5).
2. Insert **500–2000 payments** per batch (currently a fixed 25).
3. Add a **`merchants` table of 1000 medical merchants** generated with
   [Faker](https://pypi.org/project/Faker/), including many **Aspen Dental**
   locations concentrated in high-density areas across the country.
4. **Link every payment to a merchant** (`payments.merchant_id`).
5. **Weight payment locations toward high-density zip codes.**

The questions in [Clarification questions](#clarification-questions) need
answers before implementation starts. Where a question has a recommended
default, this plan is written assuming that default.

## Current state

- `backend/app/main.py` loops on a fixed grid of `POLL_SECONDS = 5.0`. Each
  batch builds `BATCH_SIZE = 25` `Payment` rows.
- Locations come from a hardcoded `STATES` dict: 51 entries, each with a
  population in millions, a dominant time zone and 2–3 metro zip codes.
  Weights are `population × time-zone bell curve ÷ zip rank`.
- `payments` columns: `id`, `created_at`, `amount_cents`, `zipcode`,
  `state`, `state_name`. Indexed on `zipcode` and `created_at`.
- The frontend reads `payments` directly for the one-hour summary, and reads
  `v_payments_state` (payments joined to `zcta_state_mapping` on `zipcode`)
  for state filtering.
- **Reference data in the database**: `zcta_population` and
  `zcta_state_mapping` hold the 2020 population of all 33,791 ZCTAs (Census
  zip code areas). `zcta_boundaries` holds each ZCTA's polygon and centroid.
  **No land area is stored**, so population density cannot be computed from
  the database yet.
- **Land area exists in the source files**: `ALAND20` (square meters) in
  `database/data_src/cb_2020_us_zcta520_500k/*.dbf`, and
  `AREALAND_ZCTA5_20` in `tab20_zcta520_county20_natl.txt`.
- There is no migrations framework. `SQLModel.metadata.create_all` creates
  missing tables but never alters existing ones.

## Design

### 1. Population density reference data

Add land area and density to the ZCTA reference data, so merchant placement
and payment weighting can use them.

- Extend `backend/tools/init_reference_tables.py` to also read
  `AREALAND_ZCTA5_20` from `database/data_src/tab20_zcta520_county20_natl.txt`.
  It is pipe-delimited, with one row per ZCTA/county piece, and the ZCTA-level
  area repeats on each piece, so take one value per ZCTA. Today
  `zcta_state_mapping` is built from the prepared
  `zcta_state_mapping_2020.csv` and does not read land area. Store the
  result in a new table `zcta_density`:

  | column | type | notes |
  |---|---|---|
  | `zcta5` | TEXT PK | joins to `zcta_state_mapping.zcta5` |
  | `land_area_sq_mi` | REAL | `AREALAND_ZCTA5_20 / 2_589_988.11` |
  | `population` | INTEGER | from the dominant `zcta_state_mapping` row |
  | `density_per_sq_mi` | REAL | `population / land_area_sq_mi`; 0 when area is 0 |
  | `state_fips` | TEXT | the dominant state |
  | `place_name` | TEXT | from `zcta_population.place_name`, for merchant city names |
  | `centroid_lon`, `centroid_lat` | REAL | copied from `zcta_boundaries` when loaded, else NULL |

- Exclude ZCTAs with zero population or zero land area (about 160 have no
  population). Exclude territories unless Q8 says otherwise.
- `verify_zcta_population.py` gains checks: the row count matches
  populated ZCTAs, density is positive, and the population total matches
  `zcta_state_mapping`.

### 2. Merchant model and table

Create `merchants` with a SQLModel `Merchant` model:

| column | type | notes |
|---|---|---|
| `id` | INTEGER PK | |
| `name` | TEXT | e.g. "Aspen Dental", "Whitfield Family Dentistry" |
| `brand` | TEXT NULL | `"Aspen Dental"` for chain locations, NULL for independents |
| `specialty` | TEXT | dental, pediatrics, dermatology, ... |
| `street_address` | TEXT | from Faker |
| `city` | TEXT | the ZCTA's `place_name`, so city and zip agree |
| `state` | TEXT | two-character abbreviation |
| `state_name` | TEXT | |
| `zipcode` | TEXT | a ZCTA from `zcta_density`; indexed |
| `activity_weight` | REAL | a relative practice size; see section 5 |
| `created_at` | INTEGER | Unix epoch |

**Where the model lives.** Both the merchant loader (`backend/tools`) and the
generator (`backend/app`) need `Merchant`. Recommendation: put `Payment` and
`Merchant` in a new `shared/src/heatmap_shared/models.py`, add `sqlmodel` to
`shared`'s dependencies, and declare `heatmap-shared` as a dependency of
`backend/app` and `backend/tools`. Neither member declares it today, which
already risks failing in CI's per-member sync. The frontend keeps its raw SQL
and is unaffected. (Q6)

### 3. Merchant generation (Faker)

A new loader, `backend/tools/init_merchants.py`, runs once, after the other
reference loaders:

```bash
cd backend/tools
uv run python init_merchants.py --count 1000 --aspen 150 --seed 42
```

- **Repeatable output.** It uses `Faker("en_US")` with a fixed seed, and
  `random.Random(seed)` for all sampling, so the same seed gives the same
  1000 merchants.
- **Idempotent.** By default it refuses to run when `merchants` already has
  rows. `--replace` deletes and regenerates, which also requires clearing
  `payments` (see section 6).
- **Medical names.** Faker has no medical provider, so the loader adds a small
  custom `Provider` with templates combined with Faker's names and words:
  - `"{last_name} Family Dentistry"`, `"{last_name} & {last_name} Orthodontics"`
  - `"{place} Pediatrics"`, `"{place} Dermatology Associates"`
  - `"{last_name} Eye Care"`, `"{place} Urgent Care"`, `"{last_name} Physical Therapy"`
  - `"{adjective} Smiles Dental"`, `"{place} Women's Health"`,
    `"{last_name} Chiropractic"`, `"{place} Family Medicine"`

  `{place}` is the ZCTA's city, or a Faker nature word such as "Cedar",
  "Riverside" or "Summit" when there is no city name. Each specialty has a
  weight, with dental the largest, and Faker's `unique` proxy prevents
  duplicate names among independents.
- **Aspen Dental locations** (Q1, Q2, Q3):
  - Count: `--aspen N`, recommended 150 of the 1000 (15%).
  - Placement is "primarily high density, across the country". ZCTAs at or
    above the 75th percentile of density are eligible. Each state gets
    locations in proportion to its population living in those ZCTAs, with at
    least one per state (Q3). Within a state, a ZCTA's chance of being picked
    is proportional to `population × sqrt(density)`, without replacement.
  - The name is `"Aspen Dental"` with `brand = "Aspen Dental"` (Q2).
- **Independent merchants** (the other 850) are placed by sampling ZCTAs
  nationally with weight `population × density^α`. α = 0.5 is the default
  (Q4). Several merchants may share a ZCTA.
- **Street addresses** come from Faker's `street_address()`. They are
  plausible but fictitious. City, state and zip always come from the chosen
  ZCTA, never from Faker, so the address and the map agree.

### 4. Payment model changes

- Add `merchant_id: int = Field(foreign_key="merchants.id", index=True)` to
  `Payment`.
- **Keep** the denormalized `zipcode`, `state` and `state_name` columns,
  copied from the merchant. `v_payments_state`, the frontend summary query
  and `idx_payments_zipcode` all depend on them, so none of them change.
- Add a view `v_payments_merchant` (payments joined to merchants) for future
  heatmap and merchant drill-down UI.
- SQLite does not enforce foreign keys unless `PRAGMA foreign_keys=ON` is
  set per connection. The generator enables it, and the frontend
  (read-only) does not need it.

### 5. Generator changes (`backend/app/main.py`)

- `POLL_SECONDS = 10.0` and `WINDOW_SECONDS = 10.0`. The fixed-grid
  scheduler and the overrun skipping stay as they are.
- **Batch size**: replace `BATCH_SIZE = 25` with `BATCH_MIN = 500` and
  `BATCH_MAX = 2000`. Recommended (Q5): follow the time of day,
  `size = BATCH_MIN + (BATCH_MAX − BATCH_MIN) × national_activity`.
  `national_activity` is the population-weighted mean of the per-zone
  bell-curve factors, normalized to 0..1, plus a small random spread (±10%)
  clamped to the range. The alternative is uniform random in
  `[500, 2000]`.
- **Loading merchants at startup.** The generator reads all merchants once,
  with their zone (from their state) and their density. It exits with a
  clear message if `merchants` is empty: "run backend/tools/init_merchants.py
  first".
- **Choosing merchants for each batch** replaces `_build_location_weights`:

  ```
  weight(merchant) = activity_weight × density_factor(zcta) × zone_activity(zone, now)
  density_factor   = (density / median_density) ** β   # β = 0.5 default (Q4)
  ```

  `random.choices(merchants, cum_weights=..., k=size)` picks the merchants.
  The cumulative weights are rebuilt once per batch, which is cheap at
  1000 merchants. Because Aspen Dental locations sit in denser ZCTAs, they
  naturally get a large share of volume.
- **`activity_weight`** is assigned at merchant creation: lognormal, so most
  practices are small and a few are busy. It may be scaled per specialty
  (Q7).
- **The `STATES` dict** shrinks to the per-state time zone only. Population
  and zip codes now come from the database. The zone stays a single dominant
  zone per state, as today.
- **Amounts** stay uniform from 100 to 10000 cents unless Q7 asks for
  per-specialty ranges.
- **Inserts** switch from `session.add_all` of ORM objects to one Core
  `insert(Payment).values([...])` per batch. At 2000 rows every 10 seconds,
  ORM object overhead is wasted work, and a single executemany keeps the
  write transaction short for the frontend reader.
- `--once` keeps its current behavior, and gains `--seed` for repeatable
  test runs.

### 6. Schema migration for existing databases

There is no migrations framework, and `payments` needs a new column. Recommended
(Q9): the generator checks at startup whether `payments` has `merchant_id`.
If it doesn't, it stops with an error telling the user to run
`backend/tools/reset_payments.py`, which drops `payments`. The 375 existing
rows are throwaway demo data. The generator then recreates the table.
Nothing is altered or deleted silently.

### 7. Data volume and retention

At an average of about 1250 rows per 10 seconds, that is about **125
rows/s, 10.8 M rows/day, roughly 1 GB/day** of table and index data. That is
fine for a demo session, but not for leaving the generator running. Options
(Q10):

- **Retention in the generator (recommended)**: every N batches, delete
  rows older than `RETENTION_HOURS` (default 24), in chunks to keep write
  locks short.
- Or none, documented as "reset with `reset_payments.py`".

The frontend's one-hour summary will scan about 450 k rows. It is covered
by `idx_payments_created_at`, so this should be fine. Re-check the timing
after implementation.

### 8. Dependencies

- `faker` goes into `backend/tools` (`[project].dependencies`) only. The
  generator never needs it. Pin it to a release that is at least a couple of
  weeks old, then `uv lock` at the root.
- `sqlmodel` goes into `shared` if the models move there (Q6).
- `heatmap-shared` goes into `backend/app` and `backend/tools`.

### 9. Tests and verification

- **New `backend/tests/` workspace member (Q11)**, with pytest unit tests
  that need no census data. They cover:
  - name generation is medical and repeatable for a given seed;
  - Aspen Dental placement: count, at least one per state, and a mean
    density above the national median;
  - batch size stays in `[500, 2000]`;
  - with a fixed seed, more payment weight lands on dense ZCTAs;
  - every payment's `zipcode`, `state` and `merchant_id` are consistent.

  The tests use a tiny fixture ZCTA table in a temporary SQLite database, set
  through `HEATMAP_DATA_DB`.
- CI's `backend` job adds `pytest` for `backend/tests`. Byte-compiling stays
  as it is.
- `verify_zcta_population.py` (or a new `verify_merchants.py`) gets
  data-level checks against the real database. It runs locally only, because
  CI has no census data.
- Manual check: run the generator for 60 s and confirm 6 batches, sizes
  in range, and that the top 10 ZCTAs by payment count are dense urban ZCTAs.

### 10. Documentation updates

- `docs/database-design.md`: the `merchants` and `zcta_density` tables, the
  `merchant_id` link, the new batch parameters and the weighting formulas.
- `README.md` and `AGENTS.md`: the new loader order
  (`init_reference_tables` → boundaries → `init_merchants`),
  `reset_payments.py`, `backend/tests`, retention, and the faker dependency.
- `CLAUDE.md` quick reference: the backend test command.

## Implementation order

1. Density data: extend `init_reference_tables.py`, add the
   `zcta_density` table and its checks.
2. Shared models (`Payment`, `Merchant`) and dependency wiring; `uv lock`.
3. `init_merchants.py` with the medical name provider and Aspen Dental
   placement.
4. `reset_payments.py` and the startup schema check.
5. Generator: 10 s interval, batch sizing, merchant-weighted sampling, Core
   bulk insert, retention.
6. `v_payments_merchant` view.
7. `backend/tests` plus CI.
8. Documentation.

Each step can be committed and verified on its own.

## Clarification questions

Please answer inline. The **recommended default** is what this plan assumes
if a question is left unanswered.

1. **Aspen Dental count.** How many of the 1000 merchants should be Aspen
   Dental locations? *Default: 150 (15%).*
2. **Aspen Dental naming.** Should every location be named plain
   "Aspen Dental", or should the name include the location, such as
   "Aspen Dental – Plano"? Aspen Dental is a real brand. Is it acceptable
   in this demo's synthetic data, given the payments attributed to it are
   fabricated? *Default: plain "Aspen Dental", with `brand` set, internal
   demo only.*
3. **"Across the country."** Must every state (and DC) have at least one
   Aspen Dental location, or only the states with dense areas?
   *Default: at least one per state, the rest proportional to dense
   population.*
4. **Density versus population.** "Higher density population zipcodes" could
   mean people per square mile, which favors small urban ZCTAs such as
   Manhattan's, or total population, which favors large suburban ZCTAs. Is a
   blend acceptable: population × density^0.5? *Default: yes, α = β = 0.5,
   as constants that are easy to tune.*
5. **Batch size.** Should the 500–2000 range follow the time of day (smallest
   overnight, largest when the US is mid-business-day), or be uniform random
   each batch? *Default: follow the time of day.*
6. **Merchant creation and model location.** Should merchants come from a
   one-time loader in `backend/tools`, with the models moved to `shared`? Or
   should the generator create them itself on first run, putting faker in
   `backend/app`? *Default: one-time loader, shared models.*
7. **Per-specialty behavior.** Should specialties change payment amounts
   (for example orthodontics higher than urgent-care copays) or practice
   size? *Default: amounts stay uniform 100–10000 cents; only
   `activity_weight` varies.*
8. **Territories.** The ZCTA data includes Puerto Rico and other
   territories. Should merchants be placed there, or only in the 50 states
   plus DC? *Default: 50 states plus DC, matching today's generator.*
9. **Existing payments.** Is it OK to drop the existing 375 `payments` rows,
   which have no merchant, through an explicit reset script? *Default:
   yes.*
10. **Retention.** At about 1 GB/day of growth, should the generator delete
    old payments, and if so after how long? *Default: delete rows older
    than 24 h.*
11. **Backend tests.** Should this work add a `backend/tests` workspace
    member and a CI test step? There is no backend test suite today.
    *Default: yes.*
12. **"Customers" versus "merchants."** The request says "a merchants table
    with 1000 customers". I read "customers" as the merchants themselves
    (the payment processor's customers), not patients or payers. Is that
    right, or do you also want a separate payer/patient entity on payments?
    *Default: merchants only.*
