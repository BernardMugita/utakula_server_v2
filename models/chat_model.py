"""What the assistant keeps between messages.

Conversations are kept only when the app asks for it, belong to one person, and
are never shown to an admin. A pending change is something the assistant has
offered to do and is waiting to be told to: one per person, since a "yes" can
only be answering the latest question.
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.models import Base


class ChatConversationModel(Base):
    __tablename__ = "chat_conversations"
    __table_args__ = (Index("idx_chat_conversations_user_updated", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4()), name="conversation_id"
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)

    messages = relationship(
        "ChatMessageModel",
        cascade="all, delete-orphan",
        order_by="ChatMessageModel.id",
    )


class ChatMessageModel(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (Index("idx_chat_messages_conversation", "conversation_id", "chat_message_id"),)

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True, name="chat_message_id"
    )
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.conversation_id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # The receipts shown under a reply, so a reopened conversation has them too.
    actions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class ChatPendingChangeModel(Base):
    __tablename__ = "chat_pending_changes"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True
    )
    change_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # The message it was offered in. It cannot be carried out in the same one.
    turn_id: Mapped[str] = mapped_column(String(36), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    summary: Mapped[str] = mapped_column(String(255), nullable=False)
    details: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
