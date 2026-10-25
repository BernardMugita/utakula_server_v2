"""Managing what a user has at home.

Deliberately thin. The pantry is a list of quantities keyed to foods; all the
judgement lives in the generator. The one piece of real logic here is seeding,
which exists because an empty pantry makes pantry mode look broken on first use.
"""

import logging
import uuid
from datetime import datetime

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from controllers.helpers.food_roles import resolve_role
from controllers.helpers.pantry_scope import PantryScope, pantry_scope
from models.food_model import FoodModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_model import MealPlanModel
from models.pantry_item_model import PantryItemModel
from schemas.pantry_schema import (
    PantryAddRequest,
    PantryItemRead,
    PantryItemRemove,
    PantryResponse,
    PantrySeedRequest,
)

logger = logging.getLogger(__name__)


class PantryController:
    """Every method works on the pantry the caller cooks from, which is a
    plan owner's when they follow a shared plan; see ``pantry_scope``."""

    @staticmethod
    def _role_of(food) -> str | None:
        """What part of a plate this food plays, or nothing if it plays none.

        Roles describe a plate, and a base ingredient is never on one. Deriving
        one for them from macro_nutrient — which is what happens to any food
        with no stored role — gives answers worse than silence: cardamom came
        back a beverage and cinnamon a staple. So a stored role is used where
        the seeding gave one (beef is a protein raw or cooked, and it is useful
        to say so) and nothing is invented where it did not.
        """
        if food is None:
            return None
        if food.role:
            return food.role
        return resolve_role(food).value if food.is_plannable else None

    @staticmethod
    def _serialize(items) -> list:
        now = datetime.utcnow()
        payload = []

        for item in items:
            food = item.food
            expires = item.expires_at
            payload.append(PantryItemRead(
                id=item.id,
                food_id=item.food_id,
                food_name=food.name if food else "(removed food)",
                image_url=food.image_url if food else None,
                role=PantryController._role_of(food),
                # A pantry legitimately holds both now: dishes cooked ahead, and
                # the flour the next batch will be made from. They cannot be
                # told apart from a name, and they do not mean the same thing to
                # a meal plan.
                is_plannable=food.is_plannable if food else True,
                quantity_grams=item.quantity_grams,
                unit=item.unit,
                purchased_at=item.purchased_at,
                expires_at=expires,
                days_until_expiry=(
                    round((expires - now).total_seconds() / 86400.0, 1)
                    if expires else None
                ),
            ))

        return payload

    def _load(self, db: Session, user_id: str):
        return (
            db.query(PantryItemModel)
            .options(joinedload(PantryItemModel.food))
            .filter(PantryItemModel.user_id == user_id)
            .order_by(PantryItemModel.updated_at.desc())
            .all()
        )

    @staticmethod
    def _response(scope: PantryScope, message: str, items, status_: str = "success"):
        return PantryResponse(
            status=status_,
            message=message,
            payload=PantryController._serialize(items),
            shared_from=scope.owner_name,
        )

    def get_pantry(self, db: Session, current_user: dict):
        try:
            scope = pantry_scope(db, current_user["user_id"])
            items = self._load(db, scope.holder_id)
            return self._response(scope, f"{len(items)} items in your stock", items)
        except Exception:
            logger.exception("Error reading pantry")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=PantryResponse(
                    status="error", message="Could not read your pantry", payload=""
                ).dict(),
            )

    def add_items(self, db: Session, request: PantryAddRequest, current_user: dict):
        """Upsert stock. Unknown foods are reported rather than silently dropped."""
        try:
            scope = pantry_scope(db, current_user["user_id"])
            user_id = scope.holder_id
            requested = {item.food_id for item in request.items}
            known = {
                food.id for food in
                db.query(FoodModel.id).filter(FoodModel.id.in_(requested)).all()
            } if requested else set()
            unknown = requested - known

            existing = {
                item.food_id: item
                for item in db.query(PantryItemModel).filter(
                    PantryItemModel.user_id == user_id,
                    PantryItemModel.food_id.in_(known),
                ).all()
            } if known else {}

            for entry in request.items:
                if entry.food_id in unknown:
                    continue

                current = existing.get(entry.food_id)
                if current:
                    current.quantity_grams = (
                        entry.quantity_grams if request.replace
                        else current.quantity_grams + entry.quantity_grams
                    )
                    current.unit = entry.unit
                    if entry.purchased_at:
                        current.purchased_at = entry.purchased_at
                    if entry.expires_at:
                        current.expires_at = entry.expires_at
                else:
                    db.add(PantryItemModel(
                        id=str(uuid.uuid4()),
                        user_id=user_id,
                        food_id=entry.food_id,
                        quantity_grams=entry.quantity_grams,
                        unit=entry.unit,
                        purchased_at=entry.purchased_at,
                        expires_at=entry.expires_at,
                    ))

            db.commit()

            message = f"{len(request.items) - len(unknown)} items saved"
            if unknown:
                message += f"; {len(unknown)} were not recognised foods"

            return self._response(scope, message, self._load(db, user_id))
        except Exception:
            db.rollback()
            logger.exception("Error updating pantry")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=PantryResponse(
                    status="error", message="Could not update your pantry", payload=""
                ).dict(),
            )

    def remove_item(self, db: Session, request: PantryItemRemove, current_user: dict):
        try:
            scope = pantry_scope(db, current_user["user_id"])
            user_id = scope.holder_id
            deleted = db.query(PantryItemModel).filter(
                PantryItemModel.user_id == user_id,
                PantryItemModel.food_id == request.food_id,
            ).delete(synchronize_session=False)
            db.commit()

            return self._response(
                scope,
                "Removed from your stock" if deleted else "That item was not in your stock",
                self._load(db, user_id),
            )
        except Exception:
            db.rollback()
            logger.exception("Error removing pantry item")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=PantryResponse(
                    status="error", message="Could not update your pantry", payload=""
                ).dict(),
            )

    def seed_from_history(self, db: Session, request: PantrySeedRequest, current_user: dict):
        """Prefill a pantry from the foods this user's saved plans already use.

        An empty pantry makes the feature look broken on first open, and asking
        someone to type their whole kitchen in is worse. Their existing plans are
        a good first guess at what they keep, and the quantities are a starting
        point they can correct.
        """
        try:
            scope = pantry_scope(db, current_user["user_id"])
            # A shared pantry seeds from the plans of the person it belongs to.
            user_id = scope.holder_id
            if db.query(PantryItemModel).filter(PantryItemModel.user_id == user_id).count():
                return self._response(
                    scope,
                    "Your pantry already has items; seeding was skipped.",
                    self._load(db, user_id),
                    status_="warning",
                )

            # Foods this user has actually planned, most-used first.
            rows = (
                db.query(
                    MealPlanFoodItemModel.food_id,
                    func.count(MealPlanFoodItemModel.id).label("uses"),
                )
                .join(MealPlanMealModel, MealPlanFoodItemModel.meal_id == MealPlanMealModel.id)
                .join(MealPlanDayModel, MealPlanMealModel.day_plan_id == MealPlanDayModel.id)
                .join(MealPlanModel, MealPlanDayModel.meal_plan_id == MealPlanModel.id)
                .filter(MealPlanModel.user_id == user_id)
                .group_by(MealPlanFoodItemModel.food_id)
                .order_by(func.count(MealPlanFoodItemModel.id).desc())
                .limit(request.limit)
                .all()
            )

            if not rows:
                return PantryResponse(
                    status="warning",
                    message="No saved plans to seed from — add your stock manually.",
                    payload=[],
                    shared_from=scope.owner_name,
                )

            for food_id, _uses in rows:
                db.add(PantryItemModel(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    food_id=food_id,
                    quantity_grams=request.default_quantity_grams,
                ))
            db.commit()

            return self._response(
                scope,
                f"Seeded {len(rows)} foods from your previous plans. "
                "Adjust the quantities to match what you actually have.",
                self._load(db, user_id),
            )
        except Exception:
            db.rollback()
            logger.exception("Error seeding pantry")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=PantryResponse(
                    status="error", message="Could not seed your pantry", payload=""
                ).dict(),
            )
