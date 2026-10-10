"""meal plan shares: who a plan is shared with, and on what terms

Replaces ``meal_plan.members``, a bare JSON list of user ids, with a row per
member carrying a status (pending until they accept), a role (viewer or
editor) and an expiry for unanswered invites.

Everyone already in a ``members`` list is carried over as accepted: they were
added without being asked, but they have been seeing the plan, and taking it
away in a migration would read as a bug. Ids that no longer name a user, and
owners listed in their own plan, are dropped. The JSON column stays for now.

Revision ID: d8b4f0a37c19
Revises: c6a2e9f14b57
Create Date: 2026-10-10

"""
import json
import uuid
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd8b4f0a37c19'
down_revision: Union[str, Sequence[str], None] = 'c6a2e9f14b57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

meal_plan = sa.table(
    'meal_plan',
    sa.column('meal_plan_id', sa.String),
    sa.column('user_id', sa.String),
    sa.column('members', sa.JSON),
)
users = sa.table('users', sa.column('user_id', sa.String))


def upgrade() -> None:
    shares = op.create_table(
        'meal_plan_shares',
        sa.Column('share_id', sa.String(length=36), nullable=False),
        sa.Column('meal_plan_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False, comment='The member, not the owner'),
        sa.Column('invited_by', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=10), nullable=False,
                  comment='viewer | editor; the owner turns editing on per member'),
        sa.Column('status', sa.String(length=10), nullable=False,
                  comment='pending | accepted | declined | revoked | left | expired'),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('responded_at', sa.DateTime(), nullable=True),
        sa.Column('expires_at', sa.DateTime(), nullable=True,
                  comment='When an unanswered invite lapses; null once answered'),
        sa.ForeignKeyConstraint(['meal_plan_id'], ['meal_plan.meal_plan_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invited_by'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('share_id'),
        sa.UniqueConstraint('share_id'),
        sa.UniqueConstraint('meal_plan_id', 'user_id', name='uq_meal_plan_share_member'),
    )
    op.create_index('ix_meal_plan_shares_meal_plan_id', 'meal_plan_shares', ['meal_plan_id'])
    op.create_index('ix_meal_plan_shares_user_id', 'meal_plan_shares', ['user_id'])

    conn = op.get_bind()
    known = {row[0] for row in conn.execute(sa.select(users.c.user_id))}
    now = datetime.utcnow()
    rows = []
    for plan_id, owner_id, members in conn.execute(
        sa.select(meal_plan.c.meal_plan_id, meal_plan.c.user_id, meal_plan.c.members)
    ):
        if isinstance(members, str):
            members = json.loads(members or "[]")
        for member_id in dict.fromkeys(str(m) for m in (members or [])):
            if member_id == str(owner_id) or member_id not in known:
                continue
            rows.append({
                'share_id': str(uuid.uuid4()),
                'meal_plan_id': plan_id,
                'user_id': member_id,
                'invited_by': owner_id,
                'role': 'viewer',
                'status': 'accepted',
                'created_at': now,
                'responded_at': now,
                'expires_at': None,
            })
    if rows:
        op.bulk_insert(shares, rows)


def downgrade() -> None:
    op.drop_index('ix_meal_plan_shares_user_id', table_name='meal_plan_shares')
    op.drop_index('ix_meal_plan_shares_meal_plan_id', table_name='meal_plan_shares')
    op.drop_table('meal_plan_shares')
