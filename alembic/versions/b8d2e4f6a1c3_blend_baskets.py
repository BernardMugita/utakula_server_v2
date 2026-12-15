"""blend baskets: several kits paid for in one M-PESA payment

A cart from the website shop becomes one blend_orders row per kit — packing,
delivery and the admin queue stay per kit — and one payment for the total.
``basket_id`` on both ties them together: settling the payment confirms or
fails every order in its basket at once. A kit bought alone keeps using
``payment_history.blend_order_id`` and leaves ``basket_id`` null.

No table: a basket is nothing but the kits and the payment that share an id.

Revision ID: b8d2e4f6a1c3
Revises: a3f7c1d9e2b6
Create Date: 2026-11-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8d2e4f6a1c3'
down_revision: Union[str, Sequence[str], None] = 'a3f7c1d9e2b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('blend_orders', sa.Column(
        'basket_id', sa.String(length=36), nullable=True,
        comment='Kits paid for together in one cart payment share this id',
    ))
    op.create_index(op.f('ix_blend_orders_basket_id'), 'blend_orders', ['basket_id'])
    op.add_column('payment_history', sa.Column(
        'basket_id', sa.String(length=36), nullable=True,
        comment='Groups the kits one cart payment covers; see blend_orders.basket_id',
    ))
    op.create_index(op.f('ix_payment_history_basket_id'), 'payment_history', ['basket_id'])


def downgrade() -> None:
    op.drop_index(op.f('ix_payment_history_basket_id'), table_name='payment_history')
    op.drop_column('payment_history', 'basket_id')
    op.drop_index(op.f('ix_blend_orders_basket_id'), table_name='blend_orders')
    op.drop_column('blend_orders', 'basket_id')
