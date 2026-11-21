"""The food library as the admin site edits it.

Every column is editable here, unlike /foods/edit_food, which the app still
uses and which only ever covered name, image, macro and meal type. Counts that
the list shows — times planned, feedback, ingredients — are fetched with one
grouped query each rather than per food.
"""

from collections import defaultdict
from typing import Dict, Iterable, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models.blend_log_model import BlendLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.food_feedback_model import FoodFeedbackModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from schemas.admin_schema import (
    FOOD_ROLES,
    MACRO_NUTRIENTS,
    NUTRIENTS,
    AdminFood,
    AdminFoodDetail,
    Calories,
    FeedbackCounts,
    FoodCreateRequest,
    FoodOptions,
    FoodUpdateRequest,
    IngredientRead,
    IngredientsRequest,
)
from utils.enums import DietaryRestriction, FoodAllergy, MedicalDietaryCondition


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Food not found")


def _meal_type_value(value) -> str:
    return getattr(value, "value", value)


def _grouped_counts(db: Session, column, food_ids: Optional[Iterable[str]] = None) -> Dict[str, int]:
    query = select(column, func.count()).group_by(column)
    if food_ids is not None:
        query = query.where(column.in_(list(food_ids)))
    return {row[0]: row[1] for row in db.execute(query)}


def _feedback_counts(db: Session, food_ids: Optional[Iterable[str]] = None) -> Dict[str, FeedbackCounts]:
    query = select(FoodFeedbackModel.food_id, FoodFeedbackModel.signal, func.count()).group_by(
        FoodFeedbackModel.food_id, FoodFeedbackModel.signal
    )
    if food_ids is not None:
        query = query.where(FoodFeedbackModel.food_id.in_(list(food_ids)))
    result: Dict[str, Dict[str, int]] = defaultdict(dict)
    for food_id, signal, count in db.execute(query):
        result[food_id][signal] = count
    return {food_id: FeedbackCounts(**counts) for food_id, counts in result.items()}


def _calories(food: FoodModel) -> Optional[Calories]:
    if food.calories is None:
        return None
    breakdown = {k: v for k, v in (food.calories.breakdown or {}).items() if v and k in NUTRIENTS}
    return Calories(total=food.calories.total, breakdown=breakdown)


def _to_admin_food(food: FoodModel, ingredients: Dict[str, int], planned: Dict[str, int],
                   feedback: Dict[str, FeedbackCounts]) -> AdminFood:
    return AdminFood(
        id=food.id,
        name=food.name,
        swahili_name=food.swahili_name,
        description=food.description,
        image_url=food.image_url,
        macro_nutrient=food.macro_nutrient,
        meal_type=_meal_type_value(food.meal_type),
        role=food.role,
        reference_portion_grams=food.reference_portion_grams,
        is_plannable=bool(food.is_plannable),
        is_perishable=bool(food.is_perishable),
        sealed_separately=bool(food.sealed_separately),
        kit_price=food.kit_price,
        allergens=food.allergens or [],
        dietary_tags=food.dietary_tags or [],
        suitable_for_conditions=food.suitable_for_conditions or [],
        calories=_calories(food),
        ingredient_count=ingredients.get(food.id, 0),
        times_planned=planned.get(food.id, 0),
        feedback=feedback.get(food.id, FeedbackCounts()),
    )


class AdminFoodController:

    def options(self) -> FoodOptions:
        return FoodOptions(
            macro_nutrients=list(MACRO_NUTRIENTS),
            meal_types=[m.value for m in MealTypeEnum],
            roles=list(FOOD_ROLES),
            allergens=[a.value for a in FoodAllergy],
            dietary_tags=[d.value for d in DietaryRestriction],
            conditions=[c.value for c in MedicalDietaryCondition],
            nutrients=list(NUTRIENTS),
        )

    def list_foods(self, db: Session) -> List[AdminFood]:
        foods = db.scalars(select(FoodModel).order_by(FoodModel.name)).all()
        ingredients = _grouped_counts(db, FoodIngredientModel.food_id)
        planned = _grouped_counts(db, MealPlanFoodItemModel.food_id)
        feedback = _feedback_counts(db)
        return [_to_admin_food(f, ingredients, planned, feedback) for f in foods]

    def _get(self, db: Session, food_id: str) -> FoodModel:
        food = db.get(FoodModel, food_id)
        if food is None:
            raise _not_found()
        return food

    def get_food(self, db: Session, food_id: str) -> AdminFoodDetail:
        food = self._get(db, food_id)
        ids = [food.id]
        base = _to_admin_food(
            food,
            _grouped_counts(db, FoodIngredientModel.food_id, ids),
            _grouped_counts(db, MealPlanFoodItemModel.food_id, ids),
            _feedback_counts(db, ids),
        )
        lines = db.execute(
            select(FoodIngredientModel, FoodModel.name)
            .join(FoodModel, FoodModel.id == FoodIngredientModel.ingredient_id)
            .where(FoodIngredientModel.food_id == food.id)
            .order_by(FoodModel.name)
        ).all()
        used_in = db.execute(
            select(FoodModel.id, FoodModel.name)
            .join(FoodIngredientModel, FoodIngredientModel.food_id == FoodModel.id)
            .where(FoodIngredientModel.ingredient_id == food.id)
            .order_by(FoodModel.name)
        ).all()
        return AdminFoodDetail(
            **base.model_dump(),
            ingredients=[
                IngredientRead(
                    ingredient_id=line.ingredient_id,
                    name=name,
                    grams_per_reference=line.grams_per_reference,
                    optional=bool(line.optional),
                )
                for line, name in lines
            ],
            used_in=[{"id": row.id, "name": row.name} for row in used_in],
        )

    def _ensure_unique_name(self, db: Session, name: str, exclude_id: Optional[str] = None) -> None:
        query = select(FoodModel.id).where(func.lower(FoodModel.name) == name.lower())
        if exclude_id:
            query = query.where(FoodModel.id != exclude_id)
        if db.scalar(query):
            raise HTTPException(status.HTTP_409_CONFLICT, f"A food named '{name}' already exists")

    def _apply(self, db: Session, food: FoodModel, fields: dict) -> None:
        calories = fields.pop("calories", None)
        if "meal_type" in fields and fields["meal_type"] is not None:
            fields["meal_type"] = MealTypeEnum(fields["meal_type"])
        for key in ("allergens", "dietary_tags", "suitable_for_conditions"):
            if key in fields and fields[key] is None:
                fields[key] = []
        for key, value in fields.items():
            setattr(food, key, value)
        if calories is not None:
            breakdown = {k: v for k, v in calories["breakdown"].items()}
            if food.calories is None:
                food.calories = CalorieModel(total=calories["total"], breakdown=breakdown)
            else:
                food.calories.total = calories["total"]
                food.calories.breakdown = breakdown

    def create_food(self, db: Session, request: FoodCreateRequest) -> AdminFoodDetail:
        self._ensure_unique_name(db, request.name)
        food = FoodModel(
            name=request.name,
            macro_nutrient=request.macro_nutrient,
            meal_type=MealTypeEnum(request.meal_type),
        )
        fields = request.model_dump(exclude_unset=True)
        for key in ("name", "macro_nutrient", "meal_type"):
            fields.pop(key, None)
        fields["calories"] = request.calories.model_dump()
        self._apply(db, food, fields)
        db.add(food)
        db.commit()
        return self.get_food(db, food.id)

    def update_food(self, db: Session, food_id: str, request: FoodUpdateRequest) -> AdminFoodDetail:
        food = self._get(db, food_id)
        fields = request.model_dump(exclude_unset=True)
        for required in ("name", "macro_nutrient", "meal_type", "reference_portion_grams",
                         "is_plannable", "is_perishable", "sealed_separately"):
            if required in fields and fields[required] is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{required} cannot be empty")
        if fields.get("name"):
            self._ensure_unique_name(db, fields["name"], exclude_id=food.id)
        if "calories" in fields and fields["calories"] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "calories cannot be removed")
        self._apply(db, food, fields)
        db.commit()
        return self.get_food(db, food.id)

    def _reaches(self, db: Session, start_ids: Iterable[str], target: str) -> bool:
        """Whether ``target`` is among the ingredients of ``start_ids``, at any depth."""
        seen, frontier = set(), set(start_ids)
        while frontier:
            if target in frontier:
                return True
            seen |= frontier
            rows = db.scalars(
                select(FoodIngredientModel.ingredient_id).where(FoodIngredientModel.food_id.in_(frontier))
            ).all()
            frontier = set(rows) - seen
        return False

    def set_ingredients(self, db: Session, food_id: str, request: IngredientsRequest) -> AdminFoodDetail:
        food = self._get(db, food_id)
        ids = [line.ingredient_id for line in request.ingredients]
        if len(set(ids)) != len(ids):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "An ingredient is listed twice")
        if food.id in ids:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A food cannot be its own ingredient")
        found = set(db.scalars(select(FoodModel.id).where(FoodModel.id.in_(ids))).all()) if ids else set()
        missing = set(ids) - found
        if missing:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown ingredient")
        # A recipe whose ingredient is (eventually) made from this food would
        # make the shopping-list expansion recurse forever.
        if ids and self._reaches(db, ids, food.id):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "That would make the recipe contain itself through another ingredient",
            )
        db.query(FoodIngredientModel).filter(FoodIngredientModel.food_id == food.id).delete()
        for line in request.ingredients:
            db.add(FoodIngredientModel(
                food_id=food.id,
                ingredient_id=line.ingredient_id,
                grams_per_reference=line.grams_per_reference,
                optional=line.optional,
            ))
        db.commit()
        return self.get_food(db, food.id)

    def delete_food(self, db: Session, food_id: str) -> None:
        food = self._get(db, food_id)
        blockers = {
            "planned meals": db.scalar(select(func.count()).where(MealPlanFoodItemModel.food_id == food.id)),
            "recipes": db.scalar(select(func.count()).where(FoodIngredientModel.ingredient_id == food.id)),
            "blend orders": db.scalar(select(func.count()).where(BlendOrderModel.blend_food_id == food.id)),
            "blend logs": db.scalar(select(func.count()).where(BlendLogModel.blend_food_id == food.id)),
        }
        in_use = {name: count for name, count in blockers.items() if count}
        if in_use:
            where = ", ".join(f"{count} {name}" for name, count in in_use.items())
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{food.name} is still used in {where}. Mark it not plannable instead.",
            )
        db.query(FoodIngredientModel).filter(FoodIngredientModel.food_id == food.id).delete()
        db.query(FoodFeedbackModel).filter(FoodFeedbackModel.food_id == food.id).delete()
        if food.calories is not None:
            db.delete(food.calories)
        db.delete(food)
        db.commit()
