"""chat history

Saved conversations, and the change the assistant is waiting to be told to make.

Revision ID: d3a8e5b1c946
Revises: c7f2a9d4e815
Create Date: 2026-12-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd3a8e5b1c946'
down_revision: Union[str, Sequence[str], None] = 'c7f2a9d4e815'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'chat_conversations',
        sa.Column('conversation_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('title', sa.String(length=80), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('conversation_id'),
    )
    op.create_index('idx_chat_conversations_user_updated', 'chat_conversations', ['user_id', 'updated_at'])
    op.create_table(
        'chat_messages',
        sa.Column('chat_message_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('conversation_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=10), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('actions', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['conversation_id'], ['chat_conversations.conversation_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('chat_message_id'),
    )
    op.create_index('idx_chat_messages_conversation', 'chat_messages', ['conversation_id', 'chat_message_id'])
    op.create_table(
        'chat_pending_changes',
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('change_id', sa.String(length=36), nullable=False),
        sa.Column('turn_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('summary', sa.String(length=255), nullable=False),
        sa.Column('details', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id'),
    )


def downgrade() -> None:
    op.drop_table('chat_pending_changes')
    op.drop_table('chat_messages')
    op.drop_table('chat_conversations')
