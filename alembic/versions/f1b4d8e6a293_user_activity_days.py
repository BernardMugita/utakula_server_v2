"""user activity days

A row for each day each person used Utakula, so active users and retention can
be counted later. Starts empty: past days were never recorded.

Revision ID: f1b4d8e6a293
Revises: e7a3c9d5b182
Create Date: 2026-12-15

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f1b4d8e6a293'
down_revision: Union[str, Sequence[str], None] = 'e7a3c9d5b182'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'user_activity_days',
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('first_active_at', sa.DateTime(), nullable=False),
        sa.Column('last_active_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', 'day'),
    )
    op.create_index('idx_user_activity_days_day', 'user_activity_days', ['day'])


def downgrade() -> None:
    op.drop_table('user_activity_days')
