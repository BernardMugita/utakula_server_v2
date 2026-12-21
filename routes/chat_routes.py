from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.chat_controller import ChatController
from schemas.chat_schema import (
    ChatRequest,
    ChatResponse,
    ConversationDetail,
    ConversationSummary,
)
from utils.auth_dependency import get_current_user

router = APIRouter(prefix="/chat", tags=["Chat"])
chat_controller = ChatController()

_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "That conversation was not found.")


class _EventStream(StreamingResponse):
    """Closes the turn when the app hangs up, rather than leaving it to the
    garbage collector: by then the database session is gone."""

    async def stream_response(self, send) -> None:
        try:
            await super().stream_response(send)
        finally:
            await self.body_iterator.aclose()


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/send", response_model=ChatResponse)
async def send_chat_message(
    request: ChatRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
    # Taken raw as well as resolved: the pantry controller wants current_user,
    # while the meal plan controller still parses the header itself. Until those
    # migrate to the dependency, a tool may need either.
    authorization: str = Header(...),
):
    """Answer one turn, running whatever tools the question needs."""
    return await chat_controller.send(db, request, current_user, authorization)


@router.post("/stream", response_class=StreamingResponse)
async def stream_chat_message(
    request: ChatRequest,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
    authorization: str = Header(...),
):
    """The same turn as server-sent events: delta, action, then done or error."""
    return _EventStream(
        chat_controller.stream(db, request, current_user, authorization),
        media_type="text/event-stream",
        # Without the second, nginx holds the reply back until it is complete.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations", response_model=list[ConversationSummary])
def list_conversations(
    db: Session = Depends(get_db_connection), current_user: dict = Depends(get_current_user)
):
    """The caller's saved conversations, latest first."""
    return chat_controller.conversations(db, current_user)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def read_conversation(
    conversation_id: str,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    found = chat_controller.conversation(db, conversation_id, current_user)
    if found is None:
        raise _NOT_FOUND
    return found


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: str,
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    if not chat_controller.delete_conversation(db, conversation_id, current_user):
        raise _NOT_FOUND
