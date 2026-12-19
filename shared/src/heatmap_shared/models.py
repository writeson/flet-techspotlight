"""SQLModel table models for every Alembic-managed table.

These models are the single definition of the non-SpatiaLite schema. The
Alembic migrations in ``backend/migrations`` create the tables, and
``alembic check`` (run by ``backend/tests``) fails when a model and the
migrations disagree. The generator (``backend/app``) and the loaders
(``backend/tools``) import their models from here.

Column types mirror what is in the database today: the census reference
tables were created with raw SQL using ``TEXT``, while ``payments`` was
created by SQLModel, whose ``str`` columns are ``VARCHAR``. Index names are
explicit so they match the ones already in existing databases.

The SpatiaLite tables (``zcta_boundaries``, ``us_state_boundaries``) are not
modeled: their loaders create them, and Alembic ignores them.
"""

from __future__ import annotations

from sqlalchemy import (
    REAL,
    Column,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlmodel import Field, SQLModel


def _text(*, nullable: bool, primary_key: bool = False) -> Column:
    """Build a ``TEXT`` column for the census tables created with raw SQL."""
    return Column(Text, nullable=nullable, primary_key=primary_key)


def _real() -> Column:
    """Build a nullable ``REAL`` column for the census tables."""
    return Column(REAL, nullable=True)


class UsState(SQLModel, table=True):
    """A state, DC or territory, keyed by its two-digit FIPS code."""

    __tablename__ = "us_states"
    __table_args__ = (UniqueConstraint("state_abbr"),)

    # The original raw-SQL table declared ``TEXT PRIMARY KEY`` without NOT
    # NULL, which SQLite treats as nullable; the model keeps that so it
    # matches existing databases.
    state_fips: str = Field(sa_column=_text(nullable=True, primary_key=True))
    state_abbr: str = Field(sa_column=_text(nullable=False))
    state_name: str = Field(sa_column=_text(nullable=False))


class ZctaStateMapping(SQLModel, table=True):
    """One (ZCTA, state) pair; multi-state ZCTAs have one row per state."""

    __tablename__ = "zcta_state_mapping"
    __table_args__ = (Index("idx_zcta_state_mapping_state", "state_fips"),)

    zcta5: str = Field(sa_column=_text(nullable=False, primary_key=True))
    population: int | None = Field(default=None)
    state_fips: str = Field(sa_column=_text(nullable=False, primary_key=True))
    pct_area: float | None = Field(default=None, sa_column=_real())
    is_dominant: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )


class ZctaPopulation(SQLModel, table=True):
    """2020 population per (state, ZCTA), from the Dexter census extract."""

    __tablename__ = "zcta_population"

    state: str = Field(sa_column=_text(nullable=False, primary_key=True))
    zcta5: str = Field(sa_column=_text(nullable=False, primary_key=True))
    zip_name: str | None = Field(default=None, sa_column=_text(nullable=True))
    pct_cbsa_type_20: float | None = Field(default=None, sa_column=_real())
    place_name: str | None = Field(default=None, sa_column=_text(nullable=True))
    pop20_zcta_state: int | None = Field(default=None)
    zip_tot_pop: int | None = Field(default=None)
    pct_state: float | None = Field(default=None, sa_column=_real())
    state2: str | None = Field(default=None, sa_column=_text(nullable=True))
    alt_zips: str | None = Field(default=None, sa_column=_text(nullable=True))
    tot_pop_acs: int | None = Field(default=None)


class ZctaDensity(SQLModel, table=True):
    """Land area and population density per populated ZCTA (50 states + DC)."""

    __tablename__ = "zcta_density"
    __table_args__ = (Index("idx_zcta_density_state", "state_fips"),)

    zcta5: str = Field(sa_column=_text(nullable=False, primary_key=True))
    land_area_sq_mi: float
    population: int
    density_per_sq_mi: float
    state_fips: str = Field(sa_column=_text(nullable=False))
    city: str | None = Field(default=None, sa_column=_text(nullable=True))
    centroid_lon: float | None = Field(default=None)
    centroid_lat: float | None = Field(default=None)


class Merchant(SQLModel, table=True):
    """A synthetic medical practice that receives payments."""

    __tablename__ = "merchants"
    __table_args__ = (
        UniqueConstraint("name"),
        Index("idx_merchants_zipcode", "zipcode"),
        Index("idx_merchants_state", "state"),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(sa_column=_text(nullable=False))
    brand: str | None = Field(default=None, sa_column=_text(nullable=True))
    specialty: str = Field(sa_column=_text(nullable=False))
    street_address: str = Field(sa_column=_text(nullable=False))
    city: str = Field(sa_column=_text(nullable=False))
    state: str = Field(sa_column=_text(nullable=False))  # two-character abbreviation
    state_name: str = Field(sa_column=_text(nullable=False))
    zipcode: str = Field(sa_column=_text(nullable=False))
    activity_weight: float
    created_at: int  # Unix epoch seconds


class Payment(SQLModel, table=True):
    """A single payment event feeding the heatmap.

    ``zipcode``, ``state`` and ``state_name`` are copied from the merchant, so
    the frontend's queries and ``v_payments_state`` keep working unchanged.
    """

    __tablename__ = "payments"
    __table_args__ = (
        Index("idx_payments_zipcode", "zipcode"),
        # Covers the API's time-window aggregates (migration 0005).
        Index(
            "idx_payments_window", "created_at", "state", "amount_cents", "merchant_id"
        ),
        Index("idx_payments_merchant_id", "merchant_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    created_at: int  # Unix epoch seconds
    amount_cents: int  # payments are stored as integer cents
    zipcode: str
    state: str  # two-character abbreviation
    state_name: str  # full state name
    merchant_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("merchants.id", name="fk_payments_merchant_id"),
            nullable=False,
        )
    )


#: Every table the migrations manage. Alembic's autogenerate ignores all
#: other tables (SpatiaLite geometry and metadata tables in particular).
MANAGED_TABLES: frozenset[str] = frozenset(SQLModel.metadata.tables)
