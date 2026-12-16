"""Link every payment to a merchant.

Existing payments have no merchant and are throwaway demo data, so they are
deleted before ``merchant_id INTEGER NOT NULL`` is added. SQLite cannot add
a foreign key to an existing table, so batch mode rebuilds ``payments``;
``v_payments_state`` reads ``payments`` and is dropped and recreated around
the rebuild. Also adds the ``v_payments_merchant`` view.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Copied from 0001 rather than imported: a migration is a snapshot and must
# not change when an earlier one is edited.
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

V_PAYMENTS_MERCHANT = """
CREATE VIEW v_payments_merchant AS
SELECT p.id,
       p.created_at,
       p.amount_cents,
       p.zipcode,
       p.state,
       p.state_name,
       p.merchant_id,
       m.name AS merchant_name,
       m.brand,
       m.specialty,
       m.city
FROM payments AS p
JOIN merchants AS m
  ON m.id = p.merchant_id
"""


def upgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_payments_state")
    op.execute("DELETE FROM payments")
    with op.batch_alter_table("payments", recreate="always") as batch:
        batch.add_column(sa.Column("merchant_id", sa.Integer(), nullable=False))
        batch.create_foreign_key(
            "fk_payments_merchant_id", "merchants", ["merchant_id"], ["id"]
        )
        batch.create_index("idx_payments_merchant_id", ["merchant_id"])
    op.execute(V_PAYMENTS_STATE)
    op.execute(V_PAYMENTS_MERCHANT)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_payments_merchant")
    op.execute("DROP VIEW IF EXISTS v_payments_state")
    with op.batch_alter_table("payments", recreate="always") as batch:
        batch.drop_index("idx_payments_merchant_id")
        batch.drop_constraint("fk_payments_merchant_id", type_="foreignkey")
        batch.drop_column("merchant_id")
    op.execute(V_PAYMENTS_STATE)
