"""meal plan sharing gates: shared plans on Plus, family plans on Elite

``shared_meal_plans`` and ``max_shared_users`` were seeded as marketing copy
long before anything enforced them, at 3 and 5. They are now the gate and the
limit: Plus shares with one partner, Elite with a household of six.
``family_meal_plans`` is new and Elite only.

Rows are matched on the type's prefix, as in c41d2e8f7a90. Downgrading removes
only the new flag and restores the old limits.

Revision ID: b3f1c7d92e40
Revises: a9d4f6e2b318
Create Date: 2026-10-10

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3f1c7d92e40'
down_revision: Union[str, Sequence[str], None] = 'a9d4f6e2b318'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Inlined rather than imported: a migration must keep describing the change it
# made even after the application code moves on.
NEW = {
    "PLUS": {"shared_meal_plans": True, "max_shared_users": 1},
    "ELITE": {"shared_meal_plans": True, "max_shared_users": 6, "family_meal_plans": True},
}
OLD_LIMITS = {"PLUS": 3, "ELITE": 5}

memberships = sa.table(
    'memberships',
    sa.column('membership_id', sa.String),
    sa.column('membership_type', sa.String),
    sa.column('features', sa.JSON),
)


def _tier(membership_type: str) -> str | None:
    kind = (membership_type or "").upper()
    for tier in ("ELITE", "PLUS"):
        if kind.startswith(tier):
            return tier
    return None


def _rewrite(update) -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(memberships.c.membership_id, memberships.c.membership_type, memberships.c.features)
    ).all()
    for membership_id, membership_type, features in rows:
        tier = _tier(membership_type)
        if tier is None:
            continue
        new = update(dict(features or {}), tier)
        if new != (features or {}):
            conn.execute(
                memberships.update()
                .where(memberships.c.membership_id == membership_id)
                .values(features=new)
            )


def upgrade() -> None:
    _rewrite(lambda features, tier: {**features, **NEW[tier]})


def downgrade() -> None:
    def revert(features, tier):
        features.pop("family_meal_plans", None)
        features["max_shared_users"] = OLD_LIMITS[tier]
        return features

    _rewrite(revert)
