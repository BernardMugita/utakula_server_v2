"""Blends as the admin site manages them.

A blend is a food with role ``blend``: a recipe of library foods, a kit price,
and nutrition derived from the recipe. Whenever the recipe changes here the
calories, macros, portion and allergens are re-derived the same way
``AthleteController.admin_create_blend`` derives them, so a blend can never
carry nutrition that disagrees with what is in it.
"""

import os
from collections import defaultdict
from decimal import Decimal
from typing import Dict, List

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers.blend_nutrition import allergen_union, dominant_macro, total_nutrition
from models.blend_log_model import BlendLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from schemas.admin_schema import (
    BLEND_ROLE,
    AdminBlend,
    BlendCreateRequest,
    BlendIngredient,
    BlendSettings,
    BlendUpdateRequest,
    Calories,
    IngredientLine,
)
from utils.enums import BlendOrderStatus

# Orders that were paid for: everything past the payment step except a refund.
PAID = (BlendOrderStatus.CONFIRMED, BlendOrderStatus.OUT_FOR_DELIVERY, BlendOrderStatus.DELIVERED)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Blend not found")


class AdminBlendController:

    def settings(self) -> BlendSettings:
        enabled = os.getenv("BLEND_ORDERS_ENABLED", "").strip().lower() in ("1", "true", "yes")
        return BlendSettings(customer_ordering_enabled=enabled)

    def _get(self, db: Session, blend_id: str) -> FoodModel:
        blend = db.get(FoodModel, blend_id)
        if blend is None or blend.role != BLEND_ROLE:
            raise _not_found()
        return blend

    def _to_admin(self, db: Session, blends: List[FoodModel]) -> List[AdminBlend]:
        ids = [b.id for b in blends]
        if not ids:
            return []
        lines = db.execute(
            select(FoodIngredientModel, FoodModel)
            .join(FoodModel, FoodModel.id == FoodIngredientModel.ingredient_id)
            .where(FoodIngredientModel.food_id.in_(ids))
            .order_by(FoodIngredientModel.grams_per_reference.desc())
        ).all()
        recipe: Dict[str, List[BlendIngredient]] = defaultdict(list)
        for line, food in lines:
            recipe[line.food_id].append(BlendIngredient(
                ingredient_id=food.id,
                name=food.name,
                grams_per_reference=line.grams_per_reference,
                optional=bool(line.optional),
                is_perishable=bool(food.is_perishable),
                sealed_separately=bool(food.sealed_separately),
            ))

        orders = {
            row[0]: (row[1], row[2])
            for row in db.execute(
                select(BlendOrderModel.blend_food_id, func.count(), func.coalesce(func.sum(BlendOrderModel.amount), 0))
                .where(BlendOrderModel.blend_food_id.in_(ids), BlendOrderModel.status.in_(PAID))
                .group_by(BlendOrderModel.blend_food_id)
            )
        }
        logs = {
            row[0]: row[1]
            for row in db.execute(
                select(BlendLogModel.blend_food_id, func.count())
                .where(BlendLogModel.blend_food_id.in_(ids))
                .group_by(BlendLogModel.blend_food_id)
            )
        }

        result = []
        for blend in blends:
            count, revenue = orders.get(blend.id, (0, 0))
            calories = None
            if blend.calories is not None:
                calories = Calories(
                    total=blend.calories.total,
                    breakdown={k: v for k, v in (blend.calories.breakdown or {}).items() if v},
                )
            result.append(AdminBlend(
                id=blend.id,
                name=blend.name,
                swahili_name=blend.swahili_name,
                description=blend.description,
                image_url=blend.image_url,
                kit_price=blend.kit_price,
                reference_portion_grams=blend.reference_portion_grams,
                macro_nutrient=blend.macro_nutrient,
                allergens=blend.allergens or [],
                suitable_for_conditions=blend.suitable_for_conditions or [],
                calories=calories,
                ingredients=recipe.get(blend.id, []),
                paid_orders=count,
                revenue=Decimal(str(revenue or 0)),
                times_logged=logs.get(blend.id, 0),
            ))
        return result

    def list_blends(self, db: Session) -> List[AdminBlend]:
        blends = db.scalars(
            select(FoodModel).where(FoodModel.role == BLEND_ROLE).order_by(FoodModel.name)
        ).all()
        return self._to_admin(db, list(blends))

    def get_blend(self, db: Session, blend_id: str) -> AdminBlend:
        return self._to_admin(db, [self._get(db, blend_id)])[0]

    def _ensure_unique_name(self, db: Session, name: str, exclude_id: str = None) -> None:
        query = select(FoodModel.id).where(func.lower(FoodModel.name) == name.lower())
        if exclude_id:
            query = query.where(FoodModel.id != exclude_id)
        if db.scalar(query):
            raise HTTPException(status.HTTP_409_CONFLICT, f"A food named '{name}' already exists")

    def _set_recipe(self, db: Session, blend: FoodModel, lines: List[IngredientLine]) -> None:
        """Replace the recipe and re-derive everything that follows from it."""
        ids = [line.ingredient_id for line in lines]
        if len(set(ids)) != len(ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "An ingredient is listed twice")
        if blend.id in ids:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A blend cannot contain itself")
        foods = {f.id: f for f in db.scalars(select(FoodModel).where(FoodModel.id.in_(ids)))}
        if set(ids) - set(foods):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown ingredient")
        if any(foods[i].role == BLEND_ROLE for i in ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A blend cannot contain another blend")

        items = [(foods[line.ingredient_id], line.grams_per_reference) for line in lines]
        kcal, breakdown = total_nutrition(items)

        db.query(FoodIngredientModel).filter(FoodIngredientModel.food_id == blend.id).delete()
        for line in lines:
            db.add(FoodIngredientModel(
                food_id=blend.id,
                ingredient_id=line.ingredient_id,
                grams_per_reference=line.grams_per_reference,
                optional=line.optional,
            ))
        blend.reference_portion_grams = max(1, int(round(sum(l.grams_per_reference for l in lines))))
        blend.macro_nutrient = dominant_macro(breakdown)
        blend.allergens = allergen_union(food for food, _ in items)
        if blend.calories is None:
            blend.calories = CalorieModel(total=int(round(kcal)), breakdown=breakdown)
        else:
            blend.calories.total = int(round(kcal))
            blend.calories.breakdown = breakdown

    def create_blend(self, db: Session, request: BlendCreateRequest) -> AdminBlend:
        self._ensure_unique_name(db, request.name)
        blend = FoodModel(
            name=request.name,
            swahili_name=request.swahili_name,
            description=request.description,
            image_url=request.image_url or "blend-default.png",
            macro_nutrient="Carbohydrate",
            meal_type=MealTypeEnum.BEVERAGE,
            role=BLEND_ROLE,
            is_plannable=False,
            dietary_tags=["vegetarian"],
            suitable_for_conditions=request.suitable_for_conditions or [],
            kit_price=request.kit_price,
        )
        try:
            db.add(blend)
            db.flush()
            self._set_recipe(db, blend, request.ingredients)
            db.commit()
        except Exception:
            # A rejected recipe must not leave a half-made blend in the session.
            db.rollback()
            raise
        return self.get_blend(db, blend.id)

    def update_blend(self, db: Session, blend_id: str, request: BlendUpdateRequest) -> AdminBlend:
        blend = self._get(db, blend_id)
        fields = request.model_dump(exclude_unset=True)
        if "name" in fields:
            if not fields["name"]:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "name cannot be empty")
            self._ensure_unique_name(db, fields["name"], exclude_id=blend.id)
        lines = fields.pop("ingredients", None)
        if "suitable_for_conditions" in fields and fields["suitable_for_conditions"] is None:
            fields["suitable_for_conditions"] = []
        if lines is not None and not lines:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A blend needs at least one ingredient")
        try:
            # Orders already placed keep the amount they were charged.
            for key, value in fields.items():
                setattr(blend, key, value)
            if lines is not None:
                self._set_recipe(db, blend, request.ingredients)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return self.get_blend(db, blend.id)

    def delete_blend(self, db: Session, blend_id: str) -> None:
        blend = self._get(db, blend_id)
        logged = db.scalar(select(func.count()).where(BlendLogModel.blend_food_id == blend.id))
        ordered = db.scalar(select(func.count()).where(BlendOrderModel.blend_food_id == blend.id))
        if logged or ordered:
            # Logs are nutrition history and orders are sales records.
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{blend.name} has {ordered} order(s) and {logged} log(s). Take it off sale instead.",
            )
        db.query(FoodIngredientModel).filter(FoodIngredientModel.food_id == blend.id).delete()
        if blend.calories is not None:
            db.delete(blend.calories)
        db.delete(blend)
        db.commit()
