"""membership feature gates: pantry, shopping list, athlete-0, preparation

The pantry, shopping list, Athlete-0 and preparation instructions are now paid
features, granted by flags in each membership's ``features`` JSON. Plus carries
the pantry and shopping list; Elite carries all four. This writes those flags
onto the membership rows that already exist — the seed script only covers a
fresh database.

Rows are matched on the type's prefix, so the monthly and annual variants of a
tier get the same flags as the tier itself. Flags are merged in, never replacing
what a row already has.

Revision ID: c41d2e8f7a90
Revises: 2b7c91a4e5d3
Create Date: 2026-10-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c41d2e8f7a90'
down_revision: Union[str, Sequence[str], None] = '2b7c91a4e5d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Inlined rather than imported: a migration must keep describing the change it
# made even after the application code moves on.
PLUS = ("pantry", "shopping_list")
ELITE = PLUS + ("athlete_zero", "preparation_instructions")
ALL = ELITE

memberships = sa.table(
    'memberships',
    sa.column('membership_id', sa.String),
    sa.column('membership_type', sa.String),
    sa.column('features', sa.JSON),
)


def _flags_for(membership_type: str) -> tuple[str, ...]:
    # SqlEnum stores the member name (PLUS, ELITE_MONTHLY, ...); accept the
    # value spelling too in case a row was written by hand.
    kind = (membership_type or "").upper()
    if kind.startswith("ELITE"):
        return ELITE
    if kind.startswith("PLUS"):
        return PLUS
    return ()


def _rewrite(update) -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(memberships.c.membership_id, memberships.c.membership_type, memberships.c.features)
    ).all()
    for membership_id, membership_type, features in rows:
        new = update(dict(features or {}), _flags_for(membership_type))
        if new != (features or {}):
            conn.execute(
                memberships.update()
                .where(memberships.c.membership_id == membership_id)
                .values(features=new)
            )


def upgrade() -> None:
    def grant(features, flags):
        for flag in flags:
            features[flag] = True
        return features

    _rewrite(grant)


def downgrade() -> None:
    def revoke(features, _flags):
        for flag in ALL:
            features.pop(flag, None)
        return features

    _rewrite(revoke)
