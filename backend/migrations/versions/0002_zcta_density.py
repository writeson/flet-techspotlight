"""Add zcta_density: land area and population density per ZCTA.

Filled by ``backend/tools/init_reference_tables.py``.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "zcta_density",
        sa.Column("zcta5", sa.Text(), primary_key=True),
        sa.Column("land_area_sq_mi", sa.Float(), nullable=False),
        sa.Column("population", sa.Integer(), nullable=False),
        sa.Column("density_per_sq_mi", sa.Float(), nullable=False),
        sa.Column("state_fips", sa.Text(), nullable=False),
        sa.Column("city", sa.Text()),
        sa.Column("centroid_lon", sa.Float()),
        sa.Column("centroid_lat", sa.Float()),
    )
    op.create_index("idx_zcta_density_state", "zcta_density", ["state_fips"])


def downgrade() -> None:
    op.drop_index("idx_zcta_density_state", table_name="zcta_density")
    op.drop_table("zcta_density")
