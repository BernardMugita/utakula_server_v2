"""Headline numbers for the public website.

No auth: the landing page shows them to anyone. Only counts leave this route,
never rows, and the result is cached in-process so a burst of visitors costs
one set of queries rather than one per page view.
"""

import threading
import time

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from connect import SessionLocal
from models.meal_plan_meal_model import MealPlanMealModel
from models.user_model import UserModel

router = APIRouter(tags=["Stats"])

CACHE_SECONDS = 600


class PublicStats(BaseModel):
    users: int
    # Distinct devices the app has registered for push notifications. The
    # stores own the true install count; this is the closest the database has.
    downloads: int
    # Breakfast, lunch and supper slots across every saved plan.
    meals_planned: int


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_cache: dict = {"value": None, "expires": 0.0}
_lock = threading.Lock()


def compute_public_stats(db: Session) -> PublicStats:
    users = db.scalar(select(func.count()).select_from(UserModel)) or 0
    downloads = db.scalar(
        select(func.count(distinct(UserModel.device_token))).where(
            UserModel.device_token.is_not(None), UserModel.device_token != ""
        )
    ) or 0
    meals = db.scalar(select(func.count()).select_from(MealPlanMealModel)) or 0
    return PublicStats(users=users, downloads=downloads, meals_planned=meals)


def clear_cache() -> None:
    with _lock:
        _cache["value"] = None
        _cache["expires"] = 0.0


@router.get("/stats/public", response_model=PublicStats)
def public_stats(response: Response, db: Session = Depends(get_db_connection)):
    """A plain def, so the queries run on the threadpool."""
    now = time.monotonic()
    with _lock:
        cached = _cache["value"]
        fresh = cached is not None and now < _cache["expires"]
    if not fresh:
        cached = compute_public_stats(db)
        with _lock:
            _cache["value"] = cached
            _cache["expires"] = now + CACHE_SECONDS
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return cached
