"""Add optional labels for the ends of a form question scale."""

import sqlalchemy as sa
from alembic import op


revision = "2c91f6ae487b"
down_revision = "7d19a4bc52e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("scale_begin_label", sa.String(255), nullable=True))
    op.add_column("questions", sa.Column("scale_end_label", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "scale_end_label")
    op.drop_column("questions", "scale_begin_label")
