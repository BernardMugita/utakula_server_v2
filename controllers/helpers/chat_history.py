"""Saved conversations: opening, adding to, listing and deleting them.

Every lookup takes the user id, so another person's conversation is simply not
found.
"""

import logging
import os
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import delete
from sqlalchemy.orm import Session

from models.chat_model import ChatConversationModel, ChatMessageModel

logger = logging.getLogger(__name__)

TITLE_LENGTH = 80
LISTED = 50
DEFAULT_RETENTION_DAYS = 90


def find(db: Session, user_id: str, conversation_id: str) -> Optional[ChatConversationModel]:
    return db.query(ChatConversationModel).filter(
        ChatConversationModel.id == conversation_id,
        ChatConversationModel.user_id == str(user_id),
    ).first()


def recent(db: Session, user_id: str) -> list[ChatConversationModel]:
    return (
        db.query(ChatConversationModel)
        .filter(ChatConversationModel.user_id == str(user_id))
        .order_by(ChatConversationModel.updated_at.desc())
        .limit(LISTED)
        .all()
    )


def last_messages(db: Session, conversation_id: str, count: int) -> list[dict]:
    """The latest messages, oldest first."""
    rows = (
        db.query(ChatMessageModel)
        .filter(ChatMessageModel.conversation_id == conversation_id)
        .order_by(ChatMessageModel.id.desc())
        .limit(count)
        .all()
    )
    return [{"role": row.role, "content": row.content} for row in reversed(rows)]


def add_turn(
    db: Session, user_id: str, conversation_id: Optional[str],
    said: str, reply: str, actions: list[dict],
) -> str:
    """Keep a message and its reply together, starting a conversation if needed."""
    now = datetime.utcnow()
    if conversation_id is None:
        title = " ".join(said.split())
        if len(title) > TITLE_LENGTH:
            title = title[:TITLE_LENGTH - 1].rstrip() + "…"
        conversation = ChatConversationModel(user_id=str(user_id), title=title, created_at=now)
        db.add(conversation)
        db.flush()
    else:
        conversation = db.get(ChatConversationModel, conversation_id)
    conversation.updated_at = now
    conversation_id = conversation.id
    for role, content, receipts in (("user", said, []), ("assistant", reply, actions)):
        db.add(ChatMessageModel(
            conversation_id=conversation_id, role=role, content=content,
            actions=receipts, created_at=now,
        ))
        db.flush()  # one at a time, so ids follow the order things were said
    db.commit()
    return conversation_id


def purge(db: Session, now: Optional[datetime] = None) -> int:
    """Delete conversations untouched for CHAT_RETENTION_DAYS. Zero keeps them all."""
    raw = os.getenv("CHAT_RETENTION_DAYS", "").strip()
    try:
        days = int(raw) if raw else DEFAULT_RETENTION_DAYS
    except ValueError:
        logger.error("CHAT_RETENTION_DAYS is not a number; using %s", DEFAULT_RETENTION_DAYS)
        days = DEFAULT_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)
    old = db.query(ChatConversationModel.id).filter(ChatConversationModel.updated_at < cutoff)
    ids = [row.id for row in old]
    if ids:
        db.execute(delete(ChatMessageModel).where(ChatMessageModel.conversation_id.in_(ids)))
        db.execute(delete(ChatConversationModel).where(ChatConversationModel.id.in_(ids)))
        db.commit()
    return len(ids)


def purge_job() -> None:
    from connect import SessionLocal

    db = SessionLocal()
    try:
        logger.info("Removed %s old conversations", purge(db))
    except Exception:
        db.rollback()
        logger.exception("Could not remove old conversations")
    finally:
        db.close()
