"""athlete profile health inputs, and names and descriptions for foods

Two additions that go together only in timing.

The athlete profile gains the health inputs a prescription needs — body goal,
allergies, conditions, restrictions. They were being read off the user record,
which has never had them, so every allergen filter silently passed.

`foods` gains a Swahili name and a description. The library has never needed
either, because "Ugali" describes itself. A blend called "Nguvu" does not.

Revision ID: 2b7c91a4e5d3
Revises: 167f474f1fb3
Create Date: 2026-08-12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2b7c91a4e5d3'
down_revision: Union[str, Sequence[str], None] = '167f474f1fb3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'athlete_profiles',
        sa.Column(
            'body_goal',
            sa.String(length=30),
            nullable=False,
            server_default=sa.text("'MAINTENANCE'"),
            comment='BodyGoal name: WEIGHT_LOSS | MUSCLE_GAIN | MAINTENANCE',
        ),
    )
    # JSON cannot carry a server default in MySQL, so these land nullable,
    # get backfilled, and are then tightened to NOT NULL.
    for column, comment in (
        ('allergies', 'FoodAllergy values the blend must not contain'),
        (
            'medical_conditions',
            'MedicalDietaryCondition values gating what may be prescribed',
        ),
        ('dietary_restrictions', 'DietaryRestriction values driving ingredient swaps'),
    ):
        op.add_column(
            'athlete_profiles',
            sa.Column(column, sa.JSON(), nullable=True, comment=comment),
        )
        op.execute(
            f"UPDATE athlete_profiles SET {column} = JSON_ARRAY() WHERE {column} IS NULL"
        )
        op.alter_column(
            'athlete_profiles',
            column,
            existing_type=sa.JSON(),
            nullable=False,
            existing_comment=comment,
        )

    op.add_column('foods', sa.Column('swahili_name', sa.String(length=60), nullable=True))
    op.add_column('foods', sa.Column('description', sa.String(length=255), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('foods', 'description')
    op.drop_column('foods', 'swahili_name')
    op.drop_column('athlete_profiles', 'dietary_restrictions')
    op.drop_column('athlete_profiles', 'medical_conditions')
    op.drop_column('athlete_profiles', 'allergies')
    op.drop_column('athlete_profiles', 'body_goal')
