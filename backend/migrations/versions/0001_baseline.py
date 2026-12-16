"""Baseline: the schema as it existed before Alembic.

Creates the census reference tables (``us_states``, ``zcta_state_mapping``,
``zcta_population``), ``payments`` as SQLModel's ``create_all`` built it, and
the ``v_payments_state`` view. A database created before Alembic already
has all of this: mark it with ``alembic stamp 0001`` instead of running this
revision.

Revision ID: 0001
Revises:
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

V_PAYMENTS_STATE = """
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
       ON us.state_fips = m.state_fips
"""


def upgrade() -> None:
    op.create_table(
        "us_states",
        # Nullable to match the original raw-SQL ``TEXT PRIMARY KEY``.
        sa.Column("state_fips", sa.Text(), primary_key=True, nullable=True),
        sa.Column("state_abbr", sa.Text(), nullable=False),
        sa.Column("state_name", sa.Text(), nullable=False),
        sa.UniqueConstraint("state_abbr"),
    )
    op.create_table(
        "zcta_state_mapping",
        sa.Column("zcta5", sa.Text(), nullable=False),
        sa.Column("population", sa.Integer()),
        sa.Column("state_fips", sa.Text(), nullable=False),
        sa.Column("pct_area", sa.REAL()),
        sa.Column("is_dominant", sa.Integer(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("zcta5", "state_fips"),
    )
    op.create_index(
        "idx_zcta_state_mapping_state", "zcta_state_mapping", ["state_fips"]
    )
    op.create_table(
        "zcta_population",
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("zcta5", sa.Text(), nullable=False),
        sa.Column("zip_name", sa.Text()),
        sa.Column("pct_cbsa_type_20", sa.REAL()),
        sa.Column("place_name", sa.Text()),
        sa.Column("pop20_zcta_state", sa.Integer()),
        sa.Column("zip_tot_pop", sa.Integer()),
        sa.Column("pct_state", sa.REAL()),
        sa.Column("state2", sa.Text()),
        sa.Column("alt_zips", sa.Text()),
        sa.Column("tot_pop_acs", sa.Integer()),
        sa.PrimaryKeyConstraint("state", "zcta5"),
    )
    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("zipcode", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("state_name", sa.String(), nullable=False),
    )
    op.create_index("idx_payments_zipcode", "payments", ["zipcode"])
    op.create_index("idx_payments_created_at", "payments", ["created_at"])
    op.execute(V_PAYMENTS_STATE)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_payments_state")
    op.drop_table("payments")
    op.drop_table("zcta_population")
    op.drop_index("idx_zcta_state_mapping_state", table_name="zcta_state_mapping")
    op.drop_table("zcta_state_mapping")
    op.drop_table("us_states")
