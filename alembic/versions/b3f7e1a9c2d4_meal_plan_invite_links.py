"""meal plan invite links: join a plan with a code, a link or a QR code

An emailed invite needs the person to have an account, and tells the owner
whether an address has one. A code needs neither. Each code is used once,
lapses after 14 days like an emailed invite, and takes a seat only when it
is claimed.

Revision ID: b3f7e1a9c2d4
Revises: a1e6c3f9d702
Create Date: 2026-10-26

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3f7e1a9c2d4'
down_revision: Union[str, Sequence[str], None] = 'a1e6c3f9d702'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'meal_plan_invite_links',
        sa.Column('link_id', sa.String(length=36), nullable=False),
        sa.Column('meal_plan_id', sa.String(length=36), nullable=False),
        sa.Column('code', sa.String(length=12), nullable=False,
                  comment='What the link and QR code carry; upper case, no lookalike characters'),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('claimed_by', sa.String(length=36), nullable=True),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['meal_plan_id'], ['meal_plan.meal_plan_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.user_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['claimed_by'], ['users.user_id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('link_id'),
        sa.UniqueConstraint('code', name='uq_meal_plan_invite_link_code'),
    )
    op.create_index('ix_meal_plan_invite_links_meal_plan_id', 'meal_plan_invite_links', ['meal_plan_id'])


def downgrade() -> None:
    # The index goes with the table. Dropping it first fails on MySQL, which
    # will not drop an index a foreign key needs.
    op.drop_table('meal_plan_invite_links')
