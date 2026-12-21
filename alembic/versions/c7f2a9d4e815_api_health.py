"""api health

Requests counted per route, and the errors among them.

Revision ID: c7f2a9d4e815
Revises: b5e8c1a7d306
Create Date: 2026-12-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c7f2a9d4e815'
down_revision: Union[str, Sequence[str], None] = 'b5e8c1a7d306'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'api_stats',
        sa.Column('starts_at', sa.DateTime(), nullable=False),
        sa.Column('method', sa.String(length=10), nullable=False),
        sa.Column('route', sa.String(length=160), nullable=False),
        sa.Column('requests', sa.Integer(), nullable=False),
        sa.Column('errors', sa.Integer(), nullable=False, comment="The server's fault"),
        sa.Column('refused', sa.Integer(), nullable=False,
                  comment='Turned down: not signed in, not found, not valid'),
        sa.Column('slow', sa.Integer(), nullable=False, comment='Took over a second'),
        sa.Column('total_ms', sa.BigInteger(), nullable=False),
        sa.Column('max_ms', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('starts_at', 'method', 'route'),
    )
    op.create_table(
        'api_errors',
        sa.Column('api_error_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('method', sa.String(length=10), nullable=False),
        sa.Column('route', sa.String(length=160), nullable=False),
        sa.Column('status', sa.Integer(), nullable=False),
        sa.Column('message', sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint('api_error_id'),
    )
    op.create_index('idx_api_errors_created', 'api_errors', ['created_at'])


def downgrade() -> None:
    op.drop_table('api_errors')
    op.drop_table('api_stats')
