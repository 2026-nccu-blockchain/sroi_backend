"""Store default and selected monthly exchange rates.

Revision ID: 8a42c6d530bf
Revises: 5c72e6a91d4b
"""

import sqlalchemy as sa
from alembic import op

revision = "8a42c6d530bf"
down_revision = "5c72e6a91d4b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("financial_proxies", sa.Column("default_exchange_rate_month", sa.String(7), nullable=True))
    op.add_column("financial_proxies", sa.Column("default_exchange_rate", sa.Numeric(), nullable=True))
    op.add_column("project_outcome_valuations", sa.Column("exchange_rate", sa.Numeric(), nullable=True))


def downgrade() -> None:
    op.drop_column("project_outcome_valuations", "exchange_rate")
    op.drop_column("financial_proxies", "default_exchange_rate")
    op.drop_column("financial_proxies", "default_exchange_rate_month")
