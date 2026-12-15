"""reset code column

A password reset code gets a column of its own. It was written over the
password, so asking for a code locked the account until the reset was finished.

Revision ID: e7a3c9d5b182
Revises: d2f6b8a4c071
Create Date: 2026-12-15

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e7a3c9d5b182'
down_revision: Union[str, Sequence[str], None] = 'd2f6b8a4c071'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('reset_code', sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'reset_code')
