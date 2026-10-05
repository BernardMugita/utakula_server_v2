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

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from schemas.pantry_schema import PantryItemRead

ChatRole = Literal["user", "assistant"]


class ChatMessageIn(BaseModel):
    """One turn of history, as the client remembers it.

    History lives on the client for now. That keeps the server stateless and
    means a conversation costs nothing to store; the price is that a
    conversation does not survive a reinstall.
    """

    role: ChatRole
    content: str = Field(..., min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    messages: list[ChatMessageIn] = Field(..., min_length=1)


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


class ChatTurnRead(BaseModel):
    reply: str
    actions: list[ChatActionRead] = []

    # Present only when a tool changed them. Null means "unchanged", which the
    # client must tell apart from "now empty" — hence Optional rather than a
    # default empty list.
    pantry: Optional[list[PantryItemRead]] = None
    meal_plan: Optional[dict[str, Any]] = None


class ChatResponse(BaseModel):
    status: str
    message: str
    payload: ChatTurnRead | str
