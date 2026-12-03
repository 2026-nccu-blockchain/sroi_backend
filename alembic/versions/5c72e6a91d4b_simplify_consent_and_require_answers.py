"""Simplify consent and require answers to all questions.

Revision ID: 5c72e6a91d4b
Revises: 07ea81ce39d2
"""

import sqlalchemy as sa
from alembic import op


revision = "5c72e6a91d4b"
down_revision = "07ea81ce39d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("consent_records", "participant_name", existing_type=sa.String(255), nullable=True)
    op.alter_column("consent_records", "is_adult", existing_type=sa.Boolean(), nullable=True)
    op.alter_column("form_consents", "requires_guardian", existing_type=sa.Boolean(), server_default=sa.false())
    op.execute(
        """
        UPDATE questions
        SET is_required = (question_type <> 'DS')
        WHERE is_required IS DISTINCT FROM (question_type <> 'DS')
        """
    )


def downgrade() -> None:
    # Restoring NOT NULL requires existing consent records to have both values.
    op.alter_column("consent_records", "participant_name", existing_type=sa.String(255), nullable=False)
    op.alter_column("consent_records", "is_adult", existing_type=sa.Boolean(), nullable=False)
    op.alter_column("form_consents", "requires_guardian", existing_type=sa.Boolean(), server_default=sa.true())
