"""Add merchants: the synthetic medical practices that receive payments.

Filled by ``backend/tools/init_merchants.py``.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "merchants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("brand", sa.Text()),
        sa.Column("specialty", sa.Text(), nullable=False),
        sa.Column("street_address", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("state_name", sa.Text(), nullable=False),
        sa.Column("zipcode", sa.Text(), nullable=False),
        sa.Column("activity_weight", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("name"),
    )
    op.create_index("idx_merchants_zipcode", "merchants", ["zipcode"])
    op.create_index("idx_merchants_state", "merchants", ["state"])


def downgrade() -> None:
    op.drop_index("idx_merchants_state", table_name="merchants")
    op.drop_index("idx_merchants_zipcode", table_name="merchants")
    op.drop_table("merchants")
