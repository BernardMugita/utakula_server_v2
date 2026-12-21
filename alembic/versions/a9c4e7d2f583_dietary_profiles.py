"""dietary profiles

Allergies, diet and medical conditions move from the Athlete-0 profile, which
only Elite subscribers have, to a record anyone can have. What is saved is
copied before the old columns go.

Going back down keeps them only for people with an Athlete-0 profile: there is
nowhere to put anyone else's.

Revision ID: a9c4e7d2f583
Revises: d3a8e5b1c946
Create Date: 2026-12-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9c4e7d2f583'
down_revision: Union[str, Sequence[str], None] = 'd3a8e5b1c946'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The old columns, with the comments they had.
_MOVED = {
    'allergies': 'FoodAllergy values the blend must not contain',
    'medical_conditions': 'MedicalDietaryCondition values gating what may be prescribed',
    'dietary_restrictions': 'DietaryRestriction values driving ingredient swaps',
}


def upgrade() -> None:
    op.create_table(
        'dietary_profiles',
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('allergies', sa.JSON(), nullable=False, comment='FoodAllergy values'),
        sa.Column('dietary_restrictions', sa.JSON(), nullable=False, comment='DietaryRestriction values'),
        sa.Column('medical_conditions', sa.JSON(), nullable=False, comment='MedicalDietaryCondition values'),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id'),
    )
    op.execute(
        "INSERT INTO dietary_profiles "
        "(user_id, allergies, dietary_restrictions, medical_conditions, updated_at) "
        "SELECT user_id, allergies, dietary_restrictions, medical_conditions, updated_at "
        "FROM athlete_profiles"
    )
    for column in _MOVED:
        op.drop_column('athlete_profiles', column)


def downgrade() -> None:
    for column, comment in _MOVED.items():
        op.add_column('athlete_profiles', sa.Column(column, sa.JSON(), nullable=True, comment=comment))
        op.execute(
            f"UPDATE athlete_profiles SET {column} = COALESCE("
            f"(SELECT d.{column} FROM dietary_profiles d WHERE d.user_id = athlete_profiles.user_id), '[]')"
        )
        op.alter_column('athlete_profiles', column, existing_type=sa.JSON(),
                        existing_comment=comment, nullable=False)
    op.drop_table('dietary_profiles')
