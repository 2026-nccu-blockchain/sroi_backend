"""extend account name length

Revision ID: 523882182574
Revises: 2c91f6ae487b
Create Date: 2026-12-10 17:59:45.894812

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '523882182574'
down_revision: Union[str, None] = '2c91f6ae487b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('accounts', 'name',
               existing_type=sa.VARCHAR(length=20),
               type_=sa.String(length=255),
               existing_nullable=False)


def downgrade() -> None:
    # 注意：若已有超過 20 字的姓名，downgrade 會失敗
    op.alter_column('accounts', 'name',
               existing_type=sa.String(length=255),
               type_=sa.VARCHAR(length=20),
               existing_nullable=False)
