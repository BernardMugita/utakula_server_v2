"""The admin site's API: /admin/*, every route behind require_admin.

Plain REST resources rather than the app's POST-everything envelope, because
this client is new and nothing depends on the old shape. The app's own routes
are untouched.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from connect import SessionLocal
from controllers.admin_food_controller import AdminFoodController
from controllers.admin_user_controller import AdminUserController
from schemas.admin_schema import (
    AdminFood,
    AdminFoodDetail,
    AdminUserDetail,
    AdminUserRow,
    FoodCreateRequest,
    FoodOptions,
    FoodUpdateRequest,
    IngredientsRequest,
    RoleRequest,
    UserStats,
)
from utils.auth_dependency import require_admin

router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(require_admin)])
foods = AdminFoodController()
users = AdminUserController()


def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/me")
def me(current_user: dict = Depends(require_admin)):
    """Who the token belongs to; the site calls it to confirm admin access."""
    return {"user_id": current_user["user_id"], "username": current_user.get("username"),
            "role": current_user.get("role")}


# ── Foods ──

@router.get("/foods/options", response_model=FoodOptions)
def food_options():
    return foods.options()


@router.get("/foods", response_model=List[AdminFood])
def list_foods(db: Session = Depends(get_db_connection)):
    return foods.list_foods(db)


@router.post("/foods", response_model=AdminFoodDetail, status_code=status.HTTP_201_CREATED)
def create_food(request: FoodCreateRequest, db: Session = Depends(get_db_connection)):
    return foods.create_food(db, request)


@router.get("/foods/{food_id}", response_model=AdminFoodDetail)
def get_food(food_id: str, db: Session = Depends(get_db_connection)):
    return foods.get_food(db, food_id)


@router.patch("/foods/{food_id}", response_model=AdminFoodDetail)
def update_food(food_id: str, request: FoodUpdateRequest, db: Session = Depends(get_db_connection)):
    return foods.update_food(db, food_id, request)


@router.put("/foods/{food_id}/ingredients", response_model=AdminFoodDetail)
def set_ingredients(food_id: str, request: IngredientsRequest, db: Session = Depends(get_db_connection)):
    return foods.set_ingredients(db, food_id, request)


@router.delete("/foods/{food_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_food(food_id: str, db: Session = Depends(get_db_connection)):
    foods.delete_food(db, food_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Users ──

@router.get("/users/stats", response_model=UserStats)
def user_stats(db: Session = Depends(get_db_connection)):
    return users.stats(db)


@router.get("/users", response_model=List[AdminUserRow])
def list_users(search: Optional[str] = Query(default=None, max_length=100),
               db: Session = Depends(get_db_connection)):
    return users.list_users(db, search)


@router.get("/users/{user_id}", response_model=AdminUserDetail)
def get_user(user_id: str, db: Session = Depends(get_db_connection)):
    return users.get_user(db, user_id)


@router.patch("/users/{user_id}/role", response_model=AdminUserRow)
def set_role(user_id: str, request: RoleRequest, db: Session = Depends(get_db_connection),
             current_user: dict = Depends(require_admin)):
    return users.set_role(db, user_id, request, current_user)
