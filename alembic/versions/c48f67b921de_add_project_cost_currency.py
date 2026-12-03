"""Add currency and monthly exchange rates to project costs.

Revision ID: c48f67b921de
Revises: 8a42c6d530bf
"""

import sqlalchemy as sa
from alembic import op


revision = "c48f67b921de"
down_revision = "8a42c6d530bf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("project_costs", sa.Column("currency", sa.String(3), nullable=False, server_default="TWD"))
    op.add_column("project_costs", sa.Column("exchange_rate_month", sa.String(7), nullable=True))
    op.add_column("project_costs", sa.Column("exchange_rate", sa.Numeric(), nullable=True))
    op.create_check_constraint(
        "ck_project_costs_exchange_rate",
        "project_costs",
        "(currency = 'TWD' AND exchange_rate_month IS NULL AND exchange_rate IS NULL) OR "
        "(currency <> 'TWD' AND exchange_rate_month IS NOT NULL AND exchange_rate IS NOT NULL AND exchange_rate > 0)",
    )


def downgrade() -> None:
    # Convert original unit prices to TWD before removing the currency fields.
    op.execute("UPDATE project_costs SET price = round(price * exchange_rate, 2) WHERE currency <> 'TWD'")
    op.drop_constraint("ck_project_costs_exchange_rate", "project_costs", type_="check")
    op.drop_column("project_costs", "exchange_rate")
    op.drop_column("project_costs", "exchange_rate_month")
    op.drop_column("project_costs", "currency")
