"""member swaps: one person eats something else at one sitting

A family plan serves one menu. A swap gives one person a different food in
place of one dish at one sitting, at the energy of their share, without
changing anyone else's plate.

Revision ID: c5a8d2f1e7b3
Revises: b3f7e1a9c2d4
Create Date: 2026-10-26

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5a8d2f1e7b3'
down_revision: Union[str, Sequence[str], None] = 'b3f7e1a9c2d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('meal_plan', sa.Column('member_swaps', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('meal_plan', 'member_swaps')
