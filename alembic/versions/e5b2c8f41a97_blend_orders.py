"""blend orders: delivered kits of a blend

``foods`` gains two columns. ``is_perishable`` marks what a sealed kit cannot
ship; the customer buys those fresh. ``kit_price`` is what a delivered kit
costs; a blend without one is not on sale.

``blend_orders`` holds one kit each: the dose as packed, what to buy fresh,
the card, and the delivery window fixed at payment.

A payment now buys either a tier or a kit, so ``payment_history.membership_id``
becomes nullable and ``blend_order_id`` joins it.

Revision ID: e5b2c8f41a97
Revises: d7e3a91b5c24
Create Date: 2026-10-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e5b2c8f41a97'
down_revision: Union[str, Sequence[str], None] = 'd7e3a91b5c24'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Fresh goods in the blends and in their allergy swaps. Everything else in them
# (oats, honey, groundnuts, milk powder, chia, dates, salt, spices) keeps
# in a sealed pack until it is delivered.
PERISHABLE = (
    'Banana',
    'Skim Milk',
    'Whole Milk',
    'Coconut Water',
    'Coconut Milk',
    'Sweet Potato (Boiled)',
)

ORDER_STATUSES = (
    'AWAITING_PAYMENT', 'PAYMENT_FAILED', 'CONFIRMED',
    'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED',
)


def upgrade() -> None:
    op.add_column('foods', sa.Column(
        'is_perishable', sa.Boolean(), server_default=sa.text('0'), nullable=False,
        comment='True for fresh goods a blend kit cannot ship: the customer buys them',
    ))
    op.add_column('foods', sa.Column(
        'kit_price', sa.Numeric(precision=10, scale=2), nullable=True,
        comment='KES price of one delivered kit; null means not on sale',
    ))
    foods = sa.table('foods', sa.column('name', sa.String), sa.column('is_perishable', sa.Boolean))
    op.execute(foods.update().where(foods.c.name.in_(PERISHABLE)).values(is_perishable=True))

    op.create_table(
        'blend_orders',
        sa.Column('blend_order_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('blend_food_id', sa.String(length=36), nullable=False),
        sa.Column('status', sa.Enum(*ORDER_STATUSES, name='blendorderstatus'), nullable=False),
        sa.Column('blend_name', sa.String(length=50), nullable=False),
        sa.Column('slot', sa.String(length=10), nullable=False, comment='pre | post'),
        sa.Column('scale', sa.Float(), nullable=False),
        sa.Column('kcal', sa.Float(), nullable=False),
        sa.Column('macros', sa.JSON(), nullable=False),
        sa.Column('packed_items', sa.JSON(), nullable=False,
                  comment='Measured and sealed in the kit: [{name, food_id, grams, optional}]'),
        sa.Column('buy_fresh', sa.JSON(), nullable=False,
                  comment='Perishables the customer adds: [{name, food_id, grams}]'),
        sa.Column('instructions', sa.JSON(), nullable=False, comment='Lines printed on the instruction card'),
        sa.Column('warnings', sa.JSON(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('delivery_address', sa.Text(), nullable=False),
        sa.Column('delivery_notes', sa.Text(), nullable=True),
        sa.Column('contact_phone', sa.String(length=15), nullable=False),
        sa.Column('delivery_window_start', sa.DateTime(), nullable=True),
        sa.Column('delivery_window_end', sa.DateTime(), nullable=True),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.Column('dispatched_at', sa.DateTime(), nullable=True),
        sa.Column('delivered_at', sa.DateTime(), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(), nullable=True),
        sa.Column('cancellation_reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['blend_food_id'], ['foods.food_id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('blend_order_id'),
        sa.UniqueConstraint('blend_order_id'),
    )
    op.create_index('ix_blend_orders_user_id', 'blend_orders', ['user_id'])

    op.alter_column(
        'payment_history', 'membership_id',
        existing_type=sa.String(length=36),
        nullable=True,
    )
    op.add_column('payment_history', sa.Column('blend_order_id', sa.String(length=36), nullable=True))
    op.create_index('ix_payment_history_blend_order_id', 'payment_history', ['blend_order_id'])
    op.create_foreign_key(
        'fk_payment_history_blend_order_id', 'payment_history', 'blend_orders',
        ['blend_order_id'], ['blend_order_id'],
    )


def downgrade() -> None:
    # Kit payments have no membership; they cannot survive the column becoming
    # required again.
    op.execute("DELETE FROM payment_history WHERE blend_order_id IS NOT NULL")
    op.drop_constraint('fk_payment_history_blend_order_id', 'payment_history', type_='foreignkey')
    op.drop_index('ix_payment_history_blend_order_id', table_name='payment_history')
    op.drop_column('payment_history', 'blend_order_id')
    op.alter_column(
        'payment_history', 'membership_id',
        existing_type=sa.String(length=36),
        nullable=False,
    )

    # Indexes go with their table. Dropping one first fails on MySQL, which
    # will not drop an index a foreign key needs.
    op.drop_table('blend_orders')
    op.drop_column('foods', 'kit_price')
    op.drop_column('foods', 'is_perishable')
