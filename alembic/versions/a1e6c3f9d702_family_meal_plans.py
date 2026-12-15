"""family meal plans: households, their members, and per-person portions

``households`` (one per Elite owner) and ``household_members``: the people a
family plan feeds, with or without an account of their own.

``meal_plan`` gains ``plan_type`` (PERSONAL or FAMILY), ``household_id`` and
``family_reference_kcal`` — the daily target the plan's grams were built for,
which each person's portion is scaled from.

``meal_plan_food_item.member_portions`` holds those portions.

Revision ID: a1e6c3f9d702
Revises: f4d9b2c6e815
Create Date: 2026-10-25

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a1e6c3f9d702'
down_revision: Union[str, Sequence[str], None] = 'f4d9b2c6e815'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'households',
        sa.Column('household_id', sa.String(length=36), nullable=False),
        sa.Column('owner_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('household_id'),
        sa.UniqueConstraint('household_id'),
        sa.UniqueConstraint('owner_id'),
    )
    op.create_table(
        'household_members',
        sa.Column('household_member_id', sa.String(length=36), nullable=False),
        sa.Column('household_id', sa.String(length=36), nullable=False),
        sa.Column('linked_user_id', sa.String(length=36), nullable=True),
        sa.Column('display_name', sa.String(length=50), nullable=False),
        sa.Column('age', sa.Integer(), nullable=True),
        sa.Column('sex', sa.String(length=10), nullable=True, comment="'male' or 'female'"),
        sa.Column('weight_kg', sa.Float(), nullable=True),
        sa.Column('height_cm', sa.Float(), nullable=True),
        sa.Column('activity_level', sa.String(length=20), nullable=False),
        sa.Column('body_goal', sa.String(length=20), nullable=False),
        sa.Column('tdee', sa.Float(), nullable=True,
                  comment='Daily energy need entered directly; wins over any calculation'),
        sa.Column('allergies', sa.JSON(), nullable=False),
        sa.Column('dietary_restrictions', sa.JSON(), nullable=False),
        sa.Column('medical_conditions', sa.JSON(), nullable=False),
        sa.Column('consented_at', sa.DateTime(), nullable=True,
                  comment="When the owner confirmed they may enter this person's details"),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['household_id'], ['households.household_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['linked_user_id'], ['users.user_id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('household_member_id'),
        sa.UniqueConstraint('household_member_id'),
        sa.UniqueConstraint('household_id', 'linked_user_id', name='uq_household_member_account'),
    )
    op.create_index('ix_household_members_household_id', 'household_members', ['household_id'])

    op.add_column('meal_plan', sa.Column(
        'plan_type', sa.String(length=10), nullable=False, server_default='PERSONAL',
    ))
    op.add_column('meal_plan', sa.Column('household_id', sa.String(length=36), nullable=True))
    op.add_column('meal_plan', sa.Column('family_reference_kcal', sa.Float(), nullable=True))
    op.create_foreign_key(
        'fk_meal_plan_household', 'meal_plan', 'households',
        ['household_id'], ['household_id'], ondelete='SET NULL',
    )
    op.add_column('meal_plan_food_item', sa.Column('member_portions', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('meal_plan_food_item', 'member_portions')
    op.drop_constraint('fk_meal_plan_household', 'meal_plan', type_='foreignkey')
    op.drop_column('meal_plan', 'family_reference_kcal')
    op.drop_column('meal_plan', 'household_id')
    op.drop_column('meal_plan', 'plan_type')
    # Indexes go with their table. Dropping one first fails on MySQL, which
    # will not drop an index a foreign key needs.
    op.drop_table('household_members')
    op.drop_table('households')
