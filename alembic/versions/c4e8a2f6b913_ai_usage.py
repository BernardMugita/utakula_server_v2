"""ai usage: one row per assistant turn, for the user dashboard

How many model calls and tokens it took to answer each message, and how many
tools the assistant ran. No message text is stored.

Revision ID: c4e8a2f6b913
Revises: b8d2e4f6a1c3
Create Date: 2026-11-22

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c4e8a2f6b913'
down_revision: Union[str, Sequence[str], None] = 'b8d2e4f6a1c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'ai_usage',
        sa.Column('ai_usage_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=False,
                  comment='The model that ran the conversation'),
        sa.Column('requests', sa.Integer(), nullable=False,
                  comment='Calls to the conversation model this turn'),
        sa.Column('recipe_requests', sa.Integer(), nullable=False,
                  comment='Calls to the recipe-writing model this turn'),
        sa.Column('prompt_tokens', sa.Integer(), nullable=False),
        sa.Column('completion_tokens', sa.Integer(), nullable=False),
        sa.Column('actions', sa.Integer(), nullable=False,
                  comment='Tools the assistant ran this turn'),
        sa.Column('ok', sa.Boolean(), nullable=False,
                  comment='False when the turn ended in an error'),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('ai_usage_id'),
    )
    op.create_index('idx_ai_usage_user_created', 'ai_usage', ['user_id', 'created_at'])


def downgrade() -> None:
    # The index goes with the table. Dropping it first fails on MySQL, which
    # uses it for the user_id foreign key.
    op.drop_table('ai_usage')
