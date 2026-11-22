"""One row per assistant turn: what it cost to answer someone.

A turn is one message from the user and the reply to it. Answering can take
several model calls (the assistant asks for tools, sees the results, asks
again) and, when it writes a recipe, a call to the smaller model too; all of
that is summed into the turn's row. No message text is kept: this records how
much the assistant was used, never what was said.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from models.models import Base


class AiUsageModel(Base):
    __tablename__ = "ai_usage"
    __table_args__ = (Index("idx_ai_usage_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4()), name="ai_usage_id"
    )
    # Cascades: a deleted account takes its usage with it.
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="The model that ran the conversation"
    )
    requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="Calls to the conversation model this turn"
    )
    recipe_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="Calls to the recipe-writing model this turn"
    )
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="Tools the assistant ran this turn"
    )
    ok: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, comment="False when the turn ended in an error"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
