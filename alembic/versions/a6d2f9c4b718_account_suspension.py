"""account suspension

When an account was suspended and why. Null means it is not.

Revision ID: a6d2f9c4b718
Revises: f1b4d8e6a293
Create Date: 2026-12-17

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a6d2f9c4b718'
down_revision: Union[str, Sequence[str], None] = 'f1b4d8e6a293'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('suspended_at', sa.DateTime(), nullable=True))
    op.add_column('users', sa.Column('suspended_reason', sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'suspended_reason')
    op.drop_column('users', 'suspended_at')
