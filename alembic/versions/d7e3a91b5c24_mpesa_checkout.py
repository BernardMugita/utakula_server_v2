"""payments: M-PESA checkout

A payment now comes before the subscription it pays for — a free user has none
until their first payment completes — so ``payment_history.subscription_id``
becomes nullable and is filled in on completion.

``provider_request_id`` holds Daraja's CheckoutRequestID, which is what the STK
callback and the status query identify a payment by. It is kept apart from
``payment_reference`` (the M-PESA receipt, shown to the user) because the
request id is half of what authenticates a callback and must never reach the
app.

Revision ID: d7e3a91b5c24
Revises: c41d2e8f7a90
Create Date: 2026-10-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7e3a91b5c24'
down_revision: Union[str, Sequence[str], None] = 'c41d2e8f7a90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        'payment_history', 'subscription_id',
        existing_type=sa.String(length=36),
        nullable=True,
    )
    op.add_column(
        'payment_history',
        sa.Column(
            'provider_request_id',
            sa.String(length=64),
            nullable=True,
            comment="The provider's id for the attempt: M-PESA CheckoutRequestID. Never sent to the app.",
        ),
    )
    op.create_index(
        'ix_payment_history_provider_request_id',
        'payment_history',
        ['provider_request_id'],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index('ix_payment_history_provider_request_id', table_name='payment_history')
    op.drop_column('payment_history', 'provider_request_id')
    # Payments that never completed have no subscription; they cannot survive
    # the column becoming required again.
    op.execute("DELETE FROM payment_history WHERE subscription_id IS NULL")
    op.alter_column(
        'payment_history', 'subscription_id',
        existing_type=sa.String(length=36),
        nullable=False,
    )
