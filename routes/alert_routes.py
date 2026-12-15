from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.alert_controller import AlertController
from schemas.alert_schema import (
    AlertListRequest,
    AlertListResponse,
    AlertMarkReadRequest,
    UnreadCountResponse,
)
from utils.auth_dependency import get_current_user

# Free for everyone: an invite has to reach people who have not paid.
router = APIRouter(prefix="/alerts", tags=["Alerts"])
alert_controller = AlertController()


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/list", response_model=AlertListResponse)
async def list_alerts(
    request: AlertListRequest = Body(default=AlertListRequest()),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """The caller's inbox, newest first. Page with `before`."""
    return alert_controller.list_alerts(db, request, current_user)


@router.post("/unread_count", response_model=UnreadCountResponse)
async def unread_count(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    """The number on the bell."""
    return alert_controller.unread_count(db, current_user)


@router.post("/mark_read", response_model=AlertListResponse)
async def mark_read(
    request: AlertMarkReadRequest = Body(...),
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    return alert_controller.mark_read(db, request, current_user)


@router.post("/mark_all_read", response_model=AlertListResponse)
async def mark_all_read(
    db: Session = Depends(get_db_connection),
    current_user: dict = Depends(get_current_user),
):
    return alert_controller.mark_all_read(db, current_user)
