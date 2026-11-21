"""costing: what ingredients cost, per-kit costs, and the target margin

``ingredient_costs`` is a price history: each row is what a food cost per
kilogram from ``effective_from`` on, so an order is costed at the prices in
force when it was paid for. ``cost_items`` are the costs on every kit beyond
its ingredients — container, sachets, delivery, M-PESA's share — as a fixed
amount or a percentage of the price. ``costing_settings`` holds named values,
the target margin first among them.

Nothing is seeded: the costs are the business's to enter.

Revision ID: a3f7c1d9e2b6
Revises: c5a8d2f1e7b3
Create Date: 2026-11-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a3f7c1d9e2b6'
down_revision: Union[str, Sequence[str], None] = 'c5a8d2f1e7b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ingredient_costs',
        sa.Column('ingredient_cost_id', sa.String(length=36), nullable=False),
        sa.Column('food_id', sa.String(length=36), nullable=False),
        sa.Column('cost_per_kg', sa.Numeric(precision=10, scale=2), nullable=False,
                  comment='KES paid per kilogram (or litre) as bought'),
        sa.Column('effective_from', sa.DateTime(), nullable=False),
        sa.Column('supplier', sa.String(length=80), nullable=True),
        sa.Column('note', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['food_id'], ['foods.food_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('ingredient_cost_id'),
    )
    op.create_index('idx_ingredient_costs_food_from', 'ingredient_costs', ['food_id', 'effective_from'])

    op.create_table(
        'cost_items',
        sa.Column('cost_item_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False,
                  comment='KES per kit, or a percentage when basis is percent_of_price'),
        sa.Column('basis', sa.String(length=20), nullable=False, comment='per_kit | percent_of_price'),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('1'), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('cost_item_id'),
    )

    op.create_table(
        'costing_settings',
        sa.Column('setting_key', sa.String(length=40), nullable=False),
        sa.Column('value', sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint('setting_key'),
    )


def downgrade() -> None:
    op.drop_table('costing_settings')
    op.drop_table('cost_items')
    # MySQL backs the foreign key with this index, so it goes with the table.
    op.drop_table('ingredient_costs')
