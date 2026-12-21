"""Wire shapes for the assistant.

The envelope matches every other router — ``status``, ``message``, ``payload`` —
so the Flutter client reads a chat turn through the same ``ApiEnvelope`` helper
it uses for the pantry, with no special case.

One shape here is not obvious: a turn can carry refreshed collections. When the
assistant adds to the pantry, the client's pantry provider does not know. Rather
than have the app refetch, the turn returns the pantry as it now stands — the
same discipline the pantry endpoints already follow, where every operation
answers with the whole list.
"""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from schemas.pantry_schema import PantryItemRead

ChatRole = Literal["user", "assistant"]


class ChatMessageIn(BaseModel):
    """One turn of history, as the client remembers it.

    History lives on the client unless it asks for the conversation to be saved.
    """

    role: ChatRole
    content: str = Field(..., min_length=1, max_length=20000)


class ChatRequest(BaseModel):
    messages: list[ChatMessageIn] = Field(..., min_length=1)
    # Continue a saved conversation. Its history is read from the server, so
    # only the last of ``messages`` is used.
    conversation_id: Optional[str] = None
    # Save this conversation from here on. The reply carries its new id.
    save: bool = False


class ChatActionRead(BaseModel):
    """Something the assistant did, in words the user recognises.

    Without this a mutation is invisible: the reply says "added it" and the user
    has only the assistant's word for it. The chip this renders is the receipt.
    """

    tool: str
    summary: str
    ok: bool = True
    # Set when the tool was refused for the user's plan, to the feature it
    # needs (feature_access.Feature value). The app renders an upgrade button.
    locked_feature: Optional[str] = None


class PendingChangeRead(BaseModel):
    """A change on offer. The app can show it with a button that sends "Yes"."""

    id: str
    kind: str
    summary: str


class ChatTurnRead(BaseModel):
    reply: str
    actions: list[ChatActionRead] = []

    # Present only when a tool changed them. Null means "unchanged", which the
    # client must tell apart from "now empty" — hence Optional rather than a
    # default empty list.
    pantry: Optional[list[PantryItemRead]] = None
    meal_plan: Optional[dict[str, Any]] = None

    # A change to the meal plan that this reply asks about.
    pending_change: Optional[PendingChangeRead] = None
    # Set when the conversation is saved.
    conversation_id: Optional[str] = None


class ChatResponse(BaseModel):
    status: str
    message: str
    payload: ChatTurnRead | str


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    created_at: datetime
    updated_at: datetime


class SavedMessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role: ChatRole
    content: str
    actions: list[ChatActionRead] = []
    created_at: datetime


class ConversationDetail(ConversationSummary):
    messages: list[SavedMessageRead]
