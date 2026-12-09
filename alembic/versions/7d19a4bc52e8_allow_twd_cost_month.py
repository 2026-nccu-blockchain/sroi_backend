"""Allow a recorded month on TWD costs.

Revision ID: 7d19a4bc52e8
Revises: c48f67b921de
"""

from alembic import op


revision = "7d19a4bc52e8"
down_revision = "c48f67b921de"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_project_costs_exchange_rate"
FOREIGN_RULE = "(currency <> 'TWD' AND exchange_rate_month IS NOT NULL AND exchange_rate IS NOT NULL AND exchange_rate > 0)"


def upgrade() -> None:
    op.drop_constraint(CONSTRAINT, "project_costs", type_="check")
    op.create_check_constraint(
        CONSTRAINT, "project_costs",
        f"(currency = 'TWD' AND exchange_rate IS NULL) OR {FOREIGN_RULE}",
    )


def downgrade() -> None:
    op.execute("UPDATE project_costs SET exchange_rate_month = NULL WHERE currency = 'TWD'")
    op.drop_constraint(CONSTRAINT, "project_costs", type_="check")
    op.create_check_constraint(
        CONSTRAINT, "project_costs",
        f"(currency = 'TWD' AND exchange_rate_month IS NULL AND exchange_rate IS NULL) OR {FOREIGN_RULE}",
    )
