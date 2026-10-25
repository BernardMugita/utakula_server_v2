"""alerts: the in-app inbox

One row per thing a user was told and may need to come back to: an invite to a
shared meal plan, a member leaving, a plan changing. Pushes are best effort;
this is the copy that is guaranteed to be there.

Revision ID: c6a2e9f14b57
Revises: b3f1c7d92e40
Create Date: 2026-10-10

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c6a2e9f14b57'
down_revision: Union[str, Sequence[str], None] = 'b3f1c7d92e40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'alerts',
        sa.Column('alert_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('alert_type', sa.String(length=30), nullable=False,
                  comment='utils.enums.AlertType value'),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False,
                  comment='What the app needs to act: meal_plan_id, share_id, ...'),
        sa.Column('read_at', sa.DateTime(), nullable=True),
        sa.Column('acted_at', sa.DateTime(), nullable=True,
                  comment="When the alert's action (accept, decline) was taken, so it is not offered twice"),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('alert_id'),
        sa.UniqueConstraint('alert_id'),
    )
    op.create_index('ix_alerts_user_created', 'alerts', ['user_id', 'created_at'])


def downgrade() -> None:
    # Indexes go with their table. Dropping one first fails on MySQL, which
    # will not drop an index a foreign key needs.
    op.drop_table('alerts')
