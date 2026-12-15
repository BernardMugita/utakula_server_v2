"""blend kits: containers, holidays, separate sachets, reminders

* ``foods.sealed_separately``: shipped in the kit, in its own sachet (ginger).
* ``blend_orders.container_ml``: 500 ml or 1 litre, whichever the dose fits.
* ``blend_orders.delivery_delay_reason``: the Sunday or holiday skipped.
* ``delivery_holidays``: holidays the calendar cannot compute (the Idds,
  one-off gazetted days).
* ``athlete_profiles`` gains a training time, training days and a reminder
  switch, which time the blend reminders.
* ``blend_notification_log``: one row per push claimed, so a reminder sent by
  one worker is not sent again by another.

Revision ID: a9d4f6e2b318
Revises: e5b2c8f41a97
Create Date: 2026-10-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9d4f6e2b318'
down_revision: Union[str, Sequence[str], None] = 'e5b2c8f41a97'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEALED_SEPARATELY = ('Ginger',)


def upgrade() -> None:
    op.add_column('foods', sa.Column(
        'sealed_separately', sa.Boolean(), server_default=sa.text('0'), nullable=False,
        comment='Shipped in a kit, but in its own sachet',
    ))
    foods = sa.table('foods', sa.column('name', sa.String), sa.column('sealed_separately', sa.Boolean))
    op.execute(foods.update().where(foods.c.name.in_(SEALED_SEPARATELY)).values(sealed_separately=True))

    op.add_column('blend_orders', sa.Column(
        'container_ml', sa.Integer(), server_default=sa.text('500'), nullable=False,
        comment='Which branded container goes in the box: 500 or 1000',
    ))
    op.add_column('blend_orders', sa.Column('delivery_delay_reason', sa.Text(), nullable=True))

    op.create_table(
        'delivery_holidays',
        sa.Column('delivery_holiday_id', sa.String(length=36), nullable=False),
        sa.Column('holiday_date', sa.Date(), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('delivery_holiday_id'),
        sa.UniqueConstraint('delivery_holiday_id'),
        sa.UniqueConstraint('holiday_date'),
    )

    op.add_column('athlete_profiles', sa.Column('training_time', sa.Time(), nullable=True))
    op.add_column('athlete_profiles', sa.Column('training_days', sa.JSON(), nullable=True))
    op.execute("UPDATE athlete_profiles SET training_days = JSON_ARRAY()")
    op.alter_column('athlete_profiles', 'training_days', existing_type=sa.JSON(), nullable=False)
    op.add_column('athlete_profiles', sa.Column(
        'blend_reminders_enabled', sa.Boolean(), server_default=sa.text('1'), nullable=False,
    ))

    op.create_table(
        'blend_notification_log',
        sa.Column('blend_notification_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=30), nullable=False),
        sa.Column('dedupe_key', sa.String(length=80), nullable=False),
        sa.Column('sent_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('blend_notification_id'),
        sa.UniqueConstraint('blend_notification_id'),
        sa.UniqueConstraint('user_id', 'kind', 'dedupe_key', name='uq_blend_notification_once'),
    )


def downgrade() -> None:
    op.drop_table('blend_notification_log')
    op.drop_column('athlete_profiles', 'blend_reminders_enabled')
    op.drop_column('athlete_profiles', 'training_days')
    op.drop_column('athlete_profiles', 'training_time')
    op.drop_table('delivery_holidays')
    op.drop_column('blend_orders', 'delivery_delay_reason')
    op.drop_column('blend_orders', 'container_ml')
    op.drop_column('foods', 'sealed_separately')
