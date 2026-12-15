"""sharing pause: freeze what members see when sharing stops

Meal planning is free and sharing is paid. When an owner's sharing pauses —
their subscription lapsed, or they hold more seats than their tier allows —
they keep editing their own plan, and members keep the version from the
moment sharing stopped. ``shared_snapshot`` holds that version;
``sharing_paused_at`` says when, and is how a pause is told from a resume.

Revision ID: f4d9b2c6e815
Revises: e2c7a5b8f063
Create Date: 2026-10-25

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f4d9b2c6e815'
down_revision: Union[str, Sequence[str], None] = 'e2c7a5b8f063'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('meal_plan', sa.Column('sharing_paused_at', sa.DateTime(), nullable=True))
    op.add_column('meal_plan', sa.Column(
        'shared_snapshot', sa.JSON(), nullable=True,
        comment='The hydrated week members see while sharing is paused',
    ))


def downgrade() -> None:
    op.drop_column('meal_plan', 'shared_snapshot')
    op.drop_column('meal_plan', 'sharing_paused_at')
