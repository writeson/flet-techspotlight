"""Covering index for the API's time-window aggregates.

Every API query filters payments by ``created_at >= since`` and reads
``state``, ``amount_cents`` or ``merchant_id``. An index on all four lets
SQLite answer them from the index alone, without visiting the table
(measured on an hour of generated data, about 405k rows: the per-state
aggregate drops from 0.18 s to 0.10 s, a single state's totals from
0.08 s to 0.01 s). It starts with ``created_at``, so it also covers
everything ``idx_payments_created_at`` did, and that index is dropped to
save the generator a write per row.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "idx_payments_window",
        "payments",
        ["created_at", "state", "amount_cents", "merchant_id"],
    )
    op.drop_index("idx_payments_created_at", table_name="payments")


def downgrade() -> None:
    op.create_index("idx_payments_created_at", "payments", ["created_at"])
    op.drop_index("idx_payments_window", table_name="payments")
