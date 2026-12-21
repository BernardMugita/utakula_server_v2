"""admin alerts

Things an admin should look at, found by a scheduled check.

Revision ID: b5e8c1a7d306
Revises: a6d2f9c4b718
Create Date: 2026-12-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b5e8c1a7d306'
down_revision: Union[str, Sequence[str], None] = 'a6d2f9c4b718'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'admin_alerts',
        sa.Column('admin_alert_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('kind', sa.String(length=40), nullable=False),
        sa.Column('alert_key', sa.String(length=120), nullable=False),
        sa.Column('severity', sa.String(length=10), nullable=False, comment='urgent | warning'),
        sa.Column('title', sa.String(length=160), nullable=False),
        sa.Column('body', sa.String(length=500), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=True),
        sa.Column('details', sa.JSON(), nullable=False),
        sa.Column('times', sa.Integer(), nullable=False, comment='How often it has happened'),
        sa.Column('first_seen_at', sa.DateTime(), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
        sa.Column('resolved_by', sa.String(length=36), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['resolved_by'], ['users.user_id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('admin_alert_id'),
    )
    op.create_index('idx_admin_alerts_key', 'admin_alerts', ['alert_key'])
    op.create_index('idx_admin_alerts_open', 'admin_alerts', ['resolved_at', 'last_seen_at'])


def downgrade() -> None:
    op.drop_table('admin_alerts')
