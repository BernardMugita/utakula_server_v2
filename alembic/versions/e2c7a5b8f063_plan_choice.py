"""plan choice: the active plan, and the plan reminders read

``users.active_meal_plan_id`` is what the dashboard shows: null for the
user's own plan, or a plan shared with them. It is deliberately not a foreign
key — ``meal_plan`` already references ``users``, and a key back would make
the tables a cycle. The application re-checks it on every read.

``notifications.reminder_meal_plan_id`` is which plan meal reminders read;
null follows the active plan.

Revision ID: e2c7a5b8f063
Revises: d8b4f0a37c19
Create Date: 2026-10-10

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e2c7a5b8f063'
down_revision: Union[str, Sequence[str], None] = 'd8b4f0a37c19'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('active_meal_plan_id', sa.String(length=36), nullable=True))
    op.add_column('notifications', sa.Column('reminder_meal_plan_id', sa.String(length=36), nullable=True))
    op.create_foreign_key(
        'fk_notifications_reminder_meal_plan', 'notifications', 'meal_plan',
        ['reminder_meal_plan_id'], ['meal_plan_id'], ondelete='SET NULL',
    )


def downgrade() -> None:
    op.drop_constraint('fk_notifications_reminder_meal_plan', 'notifications', type_='foreignkey')
    op.drop_column('notifications', 'reminder_meal_plan_id')
    op.drop_column('users', 'active_meal_plan_id')
