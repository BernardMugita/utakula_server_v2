"""user activity and audit log

When each account was created, changed, last signed in and last used; a history
of sign-ins and account events; and a log of changes to the catalogue, orders,
costing and roles.

The new users columns are null for accounts that already exist: those dates
were never recorded, and a default would invent them.

Revision ID: d2f6b8a4c071
Revises: c4e8a2f6b913
Create Date: 2026-12-15

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd2f6b8a4c071'
down_revision: Union[str, Sequence[str], None] = 'c4e8a2f6b913'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

USER_COLUMNS = ('created_at', 'updated_at', 'last_login_at', 'last_active_at')


def upgrade() -> None:
    for name in USER_COLUMNS:
        op.add_column('users', sa.Column(name, sa.DateTime(), nullable=True))

    op.create_table(
        'auth_events',
        sa.Column('auth_event_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=True),
        sa.Column('event', sa.String(length=40), nullable=False),
        sa.Column('method', sa.String(length=20), nullable=True),
        sa.Column('reason', sa.String(length=40), nullable=True),
        sa.Column('ip_address', sa.String(length=45), nullable=True),
        sa.Column('user_agent', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('auth_event_id'),
    )
    op.create_index('idx_auth_events_user_created', 'auth_events', ['user_id', 'created_at'])
    op.create_index('idx_auth_events_created', 'auth_events', ['created_at'])

    op.create_table(
        'audit_log',
        sa.Column('audit_log_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('actor_id', sa.String(length=36), nullable=False),
        sa.Column('actor_name', sa.String(length=50), nullable=True),
        sa.Column('actor_role', sa.String(length=50), nullable=True),
        sa.Column('action', sa.String(length=20), nullable=False),
        sa.Column('entity_type', sa.String(length=40), nullable=False),
        sa.Column('entity_id', sa.String(length=40), nullable=True),
        sa.Column('entity_label', sa.String(length=120), nullable=True),
        sa.Column('changes', sa.JSON(), nullable=False),
        sa.Column('ip_address', sa.String(length=45), nullable=True),
        sa.Column('user_agent', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('audit_log_id'),
    )
    op.create_index('idx_audit_log_created', 'audit_log', ['created_at'])
    op.create_index('idx_audit_log_entity', 'audit_log', ['entity_type', 'entity_id'])
    op.create_index('idx_audit_log_actor', 'audit_log', ['actor_id'])


def downgrade() -> None:
    op.drop_table('audit_log')
    # The indexes go with the table. Dropping them first fails on MySQL, which
    # uses one for the user_id foreign key.
    op.drop_table('auth_events')
    for name in reversed(USER_COLUMNS):
        op.drop_column('users', name)
