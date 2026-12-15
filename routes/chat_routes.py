from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.chat_controller import ChatController
from schemas.chat_schema import ChatRequest, ChatResponse
from utils.auth_dependency import get_current_user

router = APIRouter(prefix="/chat", tags=["Chat"])
chat_controller = ChatController()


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
