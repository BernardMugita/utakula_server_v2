# controllers/meal_plan_controller.py
import logging
from datetime import date
from fastapi import HTTPException, Header, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, joinedload, selectinload
import uuid

from models.calorie_model import CalorieModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.meal_plan_day_model import MealPlanDayModel
from models.meal_plan_meal_model import MealPlanMealModel
from models.meal_plan_food_item_model import MealPlanFoodItemModel
from models.food_model import FoodModel
from models.user_model import UserModel
from models.user_metrics_model import UserMetricsModel
from models.pantry_item_model import PantryItemModel

from schemas.meal_plan_schema import (
    MealPlanPreferences, CreateMealPlanResponse, FetchMemberPlansResponse, FoodFeedbackResponse,
    MealPlanCreate, MealPlanRead, MealPlanUpdate, RetrieveMealPlanResponse,
    SharedMealPlanRead, SuggestMealPlanResponse, SuggestedMealPlan, UpdateMealPlanResponse,
    PlanSource
)
from schemas.food_schema import FoodRead

from utils.helper_utils import HelperUtils
from controllers.helpers.meal_plan_helpers import MealPlanHelpers
from controllers.helpers.blend_ledger import kcal_logged_today
from controllers.helpers.dietary_needs import saved_needs
from controllers.helpers.pantry_ledger import PantryLedger, Recipes
from controllers.helpers.pantry_scope import ensure_pantry_access
from controllers.helpers.feature_access import Access, Feature, access_for, ensure_access
from models.food_feedback_model import FeedbackSignal
from controllers.helpers.feedback_helpers import (
    diff_signals,
    food_ids_in_plan,
    record_signals,
    standings_for,
)
from controllers.helpers.tdee_calculator import TDEECalculator
from controllers.household_controller import FAMILY, PERSONAL, family_week
from models.household_model import HouseholdModel
from controllers.meal_plan_share_controller import (
    announce_plan_update,
    editable_plan_for,
    shared_week,
    sync_sharing,
)
from utils.enums import BodyGoal, ShareStatus

utils = HelperUtils()

logger = logging.getLogger(__name__)

VALID_SIGNALS = {
    FeedbackSignal.KEPT, FeedbackSignal.REMOVED,
    FeedbackSignal.SWAPPED, FeedbackSignal.DISLIKED,
}


class MealPlanController:
    def __init__(self) -> None:
        pass

    # -------------------------------------------------------------------------
    # PRIVATE HELPERS
    # -------------------------------------------------------------------------

    @staticmethod
    def plannable_foods(db: Session) -> list:
        """Every food the planner may serve, as FoodRead.

        Base ingredients — flour, oil, dry rice — are foods so they can be
        bought and kept in a pantry, but nobody should be served 300 g of
        wheat flour as a staple.
        """
        food_list = (
            db.query(FoodModel)
            .options(
                joinedload(FoodModel.calories),
                # Eager, because FoodRead declares `ingredients`: read off
                # each model lazily that would be a query per food.
                selectinload(FoodModel.ingredients),
            )
            .filter(FoodModel.is_plannable.is_(True))
            .all()
        )
        # Read off the model rather than named field by field. The
        # hand-written version had to be kept in step with the schema by
        # hand and was not: `is_plannable` would have arrived as its
        # default True, leaving the guard inside the generator unable to
        # recognise an ingredient even when handed one.
        return [FoodRead.model_validate(food) for food in food_list]

    def _sort_day_plans(self, day_plans: list) -> list:
        """
        Sort a list of day plans (either models or dicts) chronologically 
        starting from Sunday.
        """
        day_order = {
            "Sunday": 0, "Monday": 1, "Tuesday": 2, "Wednesday": 3,
            "Thursday": 4, "Friday": 5, "Saturday": 6
        }
        
        return sorted(
            day_plans,
            key=lambda x: day_order.get(x["day"] if isinstance(x, dict) else x.day, 7)
        )

    def _populate_normalized_tables(self, db: Session, meal_plan_id: str, meal_plan_dict: list):
        """
        Given a meal_plan_id and the raw meal plan list (JSON blob structure),
        populate meal_plan_day -> meal_plan_meal -> meal_plan_food_item.
        Called on both create and update.
        """
        for day_data in meal_plan_dict:
            day_plan = MealPlanDayModel(
                id=str(uuid.uuid4()),
                meal_plan_id=meal_plan_id,
                day=day_data["day"],
                total_calories=day_data.get("total_calories", 0.0)
            )
            db.add(day_plan)
            db.flush()

            meals = day_data.get("meal_plan", {})

            for meal_type in ["breakfast", "lunch", "supper"]:
                food_list = meals.get(meal_type, [])
                if not food_list:
                    continue

                meal = MealPlanMealModel(
                    id=str(uuid.uuid4()),
                    day_plan_id=day_plan.id,
                    meal_type=meal_type
                )
                db.add(meal)
                db.flush()

                for food in food_list:
                    food_item = MealPlanFoodItemModel(
                        id=str(uuid.uuid4()),
                        meal_id=meal.id,
                        food_id=food["id"],
                        grams=food.get("grams", 0.0),
                        servings=food.get("servings", 1.0),
                        member_portions=food.get("member_portions"),
                    )
                    db.add(food_item)

    def _wipe_normalized_tables(self, db: Session, meal_plan_id: str):
        """
        Delete all normalized rows for a given meal_plan_id.
        Cascades handle meal_plan_meal and meal_plan_food_item automatically.
        """
        db.query(MealPlanDayModel).filter(
            MealPlanDayModel.meal_plan_id == meal_plan_id
        ).delete(synchronize_session=False)

    @staticmethod
    def _load_foods_for_plan(db: Session, day_plans: list) -> dict:
        """Fetch every food referenced by a plan in one query, keyed by id.

        The calorie row is eager-loaded because every caller reads it; leaving
        it lazy would just move the N+1 one level down.
        """
        food_ids = {
            food_item.food_id
            for day_plan in day_plans
            for meal in day_plan.meals
            for food_item in meal.food_items
        }

        if not food_ids:
            return {}

        foods = (
            db.query(FoodModel)
            .options(joinedload(FoodModel.calories))
            .filter(FoodModel.id.in_(food_ids))
            .all()
        )
        return {food.id: food for food in foods}

    @staticmethod
    def _portion_macros(breakdown: dict, ratio: float) -> dict:
        """Scale a stored breakdown to a portion.

        Reads defensively: the breakdown is a free-form JSON column, so a food
        missing a nutrient key would otherwise raise KeyError mid-response.
        """
        breakdown = breakdown or {}

        def amount(nutrient: str) -> float:
            entry = breakdown.get(nutrient) or {}
            return round((entry.get("amount") or 0) * ratio, 2)

        return {
            "protein_g": amount("protein"),
            "carbs_g": amount("carbohydrate"),
            "fat_g": amount("fat"),
            "fiber_g": amount("fiber"),
        }

    def _hydrate_meal_plan(self, db: Session, meal_plan: MealPlanModel) -> dict:
        """
        Build the response payload from the normalized tables, hydrating
        food data live from the foods table. Returns the same JSON structure
        the app already expects.
        """
        days_response = []

        # Sort day plans chronologically (Sunday to Saturday)
        sorted_day_plans = self._sort_day_plans(meal_plan.day_plans)

        # One query for every food in the plan, rather than one per food item
        # inside the nested loop below (~84 round trips for a seven-day plan).
        foods_by_id = self._load_foods_for_plan(db, sorted_day_plans)

        for day_plan in sorted_day_plans:
            meals_response = {"breakfast": [], "lunch": [], "supper": []}
            total_macros = {"protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "fiber_g": 0.0}

            for meal in day_plan.meals:
                for food_item in meal.food_items:
                    food = foods_by_id.get(food_item.food_id)

                    if not food:
                        logger.warning(f"Food {food_item.food_id} not found — skipping.")
                        continue

                    if not food.calories:
                        logger.warning(f"Food {food.id} has no calorie data — skipping.")
                        continue

                    reference = food.reference_portion_grams or 100
                    ratio = food_item.grams / reference

                    portion_macros = self._portion_macros(food.calories.breakdown, ratio)

                    total_calories_for_portion = round(
                        (food.calories.total / reference) * food_item.grams, 2
                    )

                    # Accumulate daily macros
                    for key in total_macros:
                        total_macros[key] = round(total_macros[key] + portion_macros[key], 2)

                    meals_response[meal.meal_type].append({
                        "id": food.id,
                        "name": food.name,
                        "grams": food_item.grams,
                        "servings": food_item.servings,
                        "image_url": food.image_url,
                        "calories_per_100g": round(
                            food.calories.total / reference * 100, 2
                        ),
                        "total_calories": total_calories_for_portion,
                        "macros": portion_macros,
                        "member_portions": food_item.member_portions,
                    })

            days_response.append({
                "day": day_plan.day,
                "meal_plan": meals_response,
                "total_calories": day_plan.total_calories,
                "total_macros": total_macros
            })

        return {
            "id": meal_plan.id,
            "user_id": str(meal_plan.user_id),
            "members": meal_plan.members,
            "meal_plan": days_response,
            "plan_type": meal_plan.plan_type or "PERSONAL",
            "household_id": meal_plan.household_id,
            "family_reference_kcal": meal_plan.family_reference_kcal,
        }

    # -------------------------------------------------------------------------
    # ENDPOINTS
    # -------------------------------------------------------------------------

    def _apply_plan_type(self, db: Session, plan: MealPlanModel, data, payload: dict):
        """Make ``plan`` the caller's family plan, or a personal one again.

        Returns a response to send instead when the request cannot be done.
        Turning a plan into a family plan is Elite; keeping or editing one is
        not, because meal planning is free.
        """
        if getattr(data, "plan_type", None) == PERSONAL:
            plan.plan_type = PERSONAL
            plan.household_id = None
            plan.family_reference_kcal = None
            return None
        if not data.household_id:
            return None

        household = db.get(HouseholdModel, data.household_id)
        if household is None or str(household.owner_id) != str(payload['user_id']):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"status": "error", "message": "That household was not found.", "payload": ""},
            )
        reference = data.family_reference_kcal or plan.family_reference_kcal
        if not reference:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={
                    "status": "error",
                    "message": "A family plan needs the target it was built for (family_reference_kcal).",
                    "payload": "",
                },
            )
        ensure_access(db, payload['user_id'], Feature.FAMILY_MEAL_PLAN, role=payload.get('role'))
        plan.plan_type = FAMILY
        plan.household_id = household.id
        plan.family_reference_kcal = reference
        return None

    def create_meal_plan(self, meal_plan_data: MealPlanCreate, db: Session, authorization: str = Header(...)):
        """
        Creates a new meal plan for a user.
        Saves to JSON blob (rollback) and populates normalized tables.
        """
        try:
            if not authorization.startswith("Bearer "):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Authorization header must start with 'Bearer '"
                )

            token = authorization[7:]
            payload = utils.validate_JWT(token)

            existing_meal_plan = db.query(MealPlanModel).filter(
                MealPlanModel.user_id == payload['user_id']
            ).first()

            if existing_meal_plan:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="User already has a meal plan."
                )

            # Sort and convert to dict
            meal_plan_dict = [
                day.dict() for day in self._sort_day_plans(meal_plan_data.meal_plan)
            ]

            new_meal_plan = MealPlanModel(
                user_id=payload['user_id'],
                members=[],
                meal_plan=meal_plan_dict
            )

            refusal = self._apply_plan_type(db, new_meal_plan, meal_plan_data, payload)
            if refusal:
                return refusal
            new_meal_plan.meal_plan = meal_plan_dict = family_week(db, new_meal_plan, meal_plan_dict)

            db.add(new_meal_plan)
            db.flush()  # Get new_meal_plan.id before populating children

            self._populate_normalized_tables(db, new_meal_plan.id, meal_plan_dict)

            db.commit()
            db.refresh(new_meal_plan)

            return {
                "status": "success",
                "message": "Meal plan created successfully",
                "payload": self._hydrate_meal_plan(db, new_meal_plan)
            }

        except HTTPException:
            raise

        except Exception as e:
            db.rollback()
            logger.error(f"Error creating meal plan: {str(e)}", exc_info=True)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=CreateMealPlanResponse(
                    status="error",
                    message="Error when creating Meal plan!",
                    payload=str(e)
                ).dict()
            )

    def get_user_meal_plan(self, db: Session, authorization: str = Header(...)):
        """
        Get user's saved meal plan, hydrated with live food data.
        """
        try:
            if not authorization.startswith("Bearer "):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Authorization header must start with 'Bearer '"
                )

            token = authorization[7:]
            payload = utils.validate_JWT(token)

            meal_plan = db.query(MealPlanModel).filter(
                MealPlanModel.user_id == payload['user_id']
            ).first()

            if not meal_plan:
                return JSONResponse(
                    status_code=status.HTTP_404_NOT_FOUND,
                    content=RetrieveMealPlanResponse(
                        status="error",
                        message="User does not have a meal plan!",
                        payload=[]
                    ).dict()
                )

            return {
                "status": "success",
                "message": "User's meal plan",
                "payload": self._hydrate_meal_plan(db, meal_plan)
            }

        except HTTPException:
            raise

        except Exception as e:
            logger.error(f"Error fetching meal plan: {str(e)}", exc_info=True)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=RetrieveMealPlanResponse(
                    status="error",
                    message="Error fetching Meal plan!",
                    payload=str(e)
                ).dict()
            )

    def submit_food_feedback(self, db: Session, request, current_user: dict):
        """Record an explicit judgement about a food.

        Edits already teach the model passively; this is for the user who wants
        to say "stop suggesting this" without waiting to be offered it again.
        """
        if request.signal not in VALID_SIGNALS:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content=FoodFeedbackResponse(
                    status="error",
                    message=f"Unknown signal. Expected one of: {', '.join(sorted(VALID_SIGNALS))}",
                ).dict(),
            )

        try:
            if not db.query(FoodModel).filter(FoodModel.id == request.food_id).first():
                return JSONResponse(
                    status_code=status.HTTP_404_NOT_FOUND,
                    content=FoodFeedbackResponse(
                        status="error", message="That food does not exist."
                    ).dict(),
                )

            record_signals(db, current_user["user_id"], [(request.food_id, request.signal)])
            db.commit()

            return FoodFeedbackResponse(
                status="success", message="Thanks — we will factor that into your next plan."
            )
        except Exception:
            db.rollback()
            logger.exception("Error recording food feedback")
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=FoodFeedbackResponse(
                    status="error", message="Could not record your feedback."
                ).dict(),
            )

    def update_user_meal_plan(self, db: Session, meal_plan_data: MealPlanUpdate, authorization: str):
        """
        Update user's meal plan.
        Wipes and rebuilds normalized tables. Updates JSON blob as rollback.
        """
        try:
            if not authorization.startswith("Bearer "):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Authorization header must start with 'Bearer '"
                )

            token = authorization[7:]
            payload = utils.validate_JWT(token)

            meal_plan_info = db.query(MealPlanModel).filter(
                MealPlanModel.user_id == payload['user_id']
            ).first()

            # Someone else's plan: only as an editor of a share that is not
            # paused. Naming one's own plan by id is the same as not naming it.
            target_id = meal_plan_data.meal_plan_id
            if target_id and (meal_plan_info is None or target_id != meal_plan_info.id):
                meal_plan_info, refusal = editable_plan_for(db, payload['user_id'], target_id)
                if refusal:
                    code, reason = refusal
                    return JSONResponse(
                        status_code=code,
                        content=UpdateMealPlanResponse(
                            status="error",
                            message=reason,
                            payload=reason
                        ).dict()
                    )

            if not meal_plan_info:
                return JSONResponse(
                    status_code=status.HTTP_404_NOT_FOUND,
                    content=UpdateMealPlanResponse(
                        status="error",
                        message="Error fetching Meal plan!",
                        payload="User does not have a meal plan."
                    ).dict()
                )

            # Sort and convert to dict
            meal_plan_dict = [
                day.dict() for day in self._sort_day_plans(meal_plan_data.meal_plan)
            ]

            if meal_plan_dict == meal_plan_info.meal_plan:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=UpdateMealPlanResponse(
                        status="error",
                        message="Error updating Meal plan!",
                        payload="No changes were made to the meal plan."
                    ).dict()
                )

            # Before anything changes: if sharing has just paused, members keep
            # the week as it stands now, not the one about to be saved.
            sync_sharing(db, meal_plan_info)

            # What the user changed is the most honest signal we get about
            # our own suggestions, and it costs the client nothing to collect.
            record_signals(
                db,
                payload['user_id'],
                diff_signals(
                    food_ids_in_plan(meal_plan_info.meal_plan),
                    food_ids_in_plan(meal_plan_dict),
                ),
            )

            # Only the owner decides what kind of plan it is.
            if str(meal_plan_info.user_id) == str(payload['user_id']):
                refusal = self._apply_plan_type(db, meal_plan_info, meal_plan_data, payload)
                if refusal:
                    return refusal
            meal_plan_dict = family_week(db, meal_plan_info, meal_plan_dict)

            # Update JSON blob (rollback copy)
            meal_plan_info.meal_plan = meal_plan_dict

            # Wipe and rebuild normalized tables
            self._wipe_normalized_tables(db, meal_plan_info.id)
            db.flush()
            self._populate_normalized_tables(db, meal_plan_info.id, meal_plan_dict)

            db.commit()
            db.refresh(meal_plan_info)

            # Best effort: the plan is saved whether or not anyone is told.
            try:
                announce_plan_update(db, meal_plan_info, payload['user_id'])
            except Exception:
                db.rollback()
                logger.warning("Could not announce a plan update", exc_info=True)

            return {
                "status": "success",
                "message": "Meal plan updated successfully",
                "payload": self._hydrate_meal_plan(db, meal_plan_info)
            }

        except HTTPException:
            raise

        except Exception as e:
            db.rollback()
            logger.error(f"Error updating meal plan: {str(e)}", exc_info=True)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=UpdateMealPlanResponse(
                    status="error",
                    message="Error updating Meal plan!",
                    payload=str(e)
                ).dict()
            )

    def get_member_meal_plans(self, db: Session, authorization: str = Header(...)):
        """Retrieve meal plans shared with the logged-in user."""
        try:
            if not authorization.startswith("Bearer "):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Authorization header must start with 'Bearer '"
                )

            token = authorization[7:]
            payload = utils.validate_JWT(token)

            user_id = payload.get("user_id")
            if not user_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid token: user_id not found in payload"
                )

            # Accepted shares, not the members JSON: a JSON "contains" on a
            # list of ids matched substrings, and knew nothing of pending or
            # departed members. No plans is an answer, not a 404.
            list_of_meal_plans = (
                db.query(MealPlanModel)
                .join(MealPlanShareModel, MealPlanShareModel.meal_plan_id == MealPlanModel.id)
                .filter(
                    MealPlanShareModel.user_id == user_id,
                    MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
                )
                .all()
            )

            response_payload = []
            for plan in list_of_meal_plans:
                owner_user = db.query(UserModel).filter(
                    UserModel.id == plan.user_id
                ).first()

                if not owner_user:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Owner with user_id {plan.user_id} not found"
                    )

                hydrated = self._hydrate_meal_plan(db, plan)
                hydrated["meal_plan"] = shared_week(db, plan)
                hydrated["owner"] = owner_user.username
                response_payload.append(hydrated)

            return {
                "status": "success",
                "message": "Meal plans retrieved successfully",
                "payload": response_payload
            }

        except HTTPException:
            raise

        except Exception as e:
            logger.error(f"Error fetching member meal plans: {str(e)}", exc_info=True)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=FetchMemberPlansResponse(
                    status="error",
                    message="Error retrieving Meal Plans!",
                    payload=str(e)
                ).dict()
            )

    # -------------------------------------------------------------------------
    # SUGGESTION (unchanged — needs separate attention)
    # -------------------------------------------------------------------------

    async def suggest_meal_plan(
        self,
        meal_plan_preferences: MealPlanPreferences,
        db: Session,
        authorization: str = Header(...)
    ):
        """
        Suggests an intelligent meal plan based on TDEE or manual calorie target.
        Returns a preview — not saved to DB. User can pass the payload to
        /meal_plans/add_new_plan to save it.
        """
        try:
            if not authorization.startswith("Bearer "):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Authorization header must start with 'Bearer '"
                )

            token = authorization[7:]
            payload = utils.validate_JWT(token)
            user_id = payload['user_id']

            if meal_plan_preferences.body_goal not in BodyGoal.__members__:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid body goal. Must be one of: {', '.join(BodyGoal.__members__.keys())}"
                )

            calculated_tdee = None
            target_calories = None
            # Protein targets scale with bodyweight, not with intake. When the
            # user has no metrics the generator falls back to a percentage
            # split rather than refusing to plan.
            weight_kg = None

            if meal_plan_preferences.use_calculated_tdee:
                user_metrics = db.query(UserMetricsModel).filter(
                    UserMetricsModel.user_id == user_id,
                    UserMetricsModel.is_current == True
                ).first()

                if not user_metrics:
                    return JSONResponse(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        content=SuggestMealPlanResponse(
                            status="error",
                            message="No user metrics found. Please complete your profile first or provide a manual calorie target.",
                            payload=[]
                        ).dict()
                    )

                calculated_tdee = user_metrics.calculated_tdee
                weight_kg = user_metrics.weight_kg
                target_calories = TDEECalculator.adjust_for_body_goal(
                    calculated_tdee,
                    meal_plan_preferences.body_goal
                )
                logger.info(f"Using calculated TDEE: {calculated_tdee:.0f} kcal, adjusted to {target_calories:.0f} for {meal_plan_preferences.body_goal}")

            else:
                if not meal_plan_preferences.daily_calorie_target:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Daily calorie target is required when not using calculated TDEE."
                    )
                target_calories = float(meal_plan_preferences.daily_calorie_target)
                logger.info(f"Using manual calorie target: {target_calories:.0f} kcal")

            if target_calories < 1200:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Daily calorie target should be at least 1200 calories for health safety."
                )

            if target_calories > 5000:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Daily calorie target seems unusually high. Please verify."
                )

            # ── Athlete-0 reconciliation ─────────────────────────────────────
            # Blends are food. Left out of the target, a Muscle Gain athlete on
            # 2,800 kcal drinking a 650 kcal recovery blend eats 3,450 and gains
            # fat while the app congratulates them. Floored at BMR so the
            # correction can never prescribe a starvation day.
            blend_kcal_today = kcal_logged_today(db, user_id)

            if blend_kcal_today > 0:
                bmr_floor = 1200.0
                if meal_plan_preferences.use_calculated_tdee and user_metrics:
                    lbm = TDEECalculator.calculate_lean_body_mass(
                        user_metrics.weight_kg, user_metrics.body_fat_percentage
                    )
                    bmr_floor = TDEECalculator.calculate_bmr_katch_mcardle(lbm)

                target_calories = max(target_calories - blend_kcal_today, bmr_floor)
                logger.info(
                    f"Athlete-0 reconciliation: subtracted {blend_kcal_today:.0f} kcal "
                    f"from logged blends. Adjusted meal plan target to {target_calories:.0f} kcal (BMR floor: {bmr_floor:.0f})"
                )

            # Fetch and convert foods. Base ingredients — flour, oil, dry rice —
            # are foods so they can be bought and kept in a pantry, but nobody
            # should be served 300 g of wheat flour as a staple.
            food_read_list = self.plannable_foods(db)

            if not food_read_list:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="No foods available in the database."
                )

            logger.info(f"Loaded {len(food_read_list)} foods for user {user_id}")

            # Filter by dietary requirements. A saved allergy always counts: a
            # form that did not know about it is no reason to serve it. Diet and
            # conditions sent with the request are a choice for this plan, so
            # the saved ones stand in only when none were sent.
            saved = saved_needs(db, user_id)
            sent = meal_plan_preferences.model_fields_set
            outcome = MealPlanHelpers.filter_with_diagnostics(
                (meal_plan_preferences.dietary_restrictions or [])
                if "dietary_restrictions" in sent else saved.dietary_restrictions,
                sorted({*(meal_plan_preferences.allergies or []), *saved.allergies}),
                (meal_plan_preferences.medical_conditions or [])
                if "medical_conditions" in sent else saved.medical_conditions,
                food_read_list
            )

            # Generating a week from a handful of survivors is what reads as
            # random. Name the requirement that emptied the pool instead.
            if not outcome.is_viable:
                logger.warning("Candidate pool not viable: %s", outcome.summary())
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content=SuggestMealPlanResponse(
                        status="warning",
                        message=outcome.explain(),
                        payload=[]
                    ).dict()
                )

            filtered_foods = outcome.foods
            logger.info(f"After dietary filtering: {len(filtered_foods)} foods available")

            # Seeded on the user and the ISO week, so asking twice in the same
            # week returns the same plan rather than reshuffling underneath them.
            iso_year, iso_week, _ = date.today().isocalendar()

            seed_parts = (user_id, iso_year, iso_week)
            standings = standings_for(db, user_id)

            # Both modes run the same pipeline; pantry mode restricts the
            # candidate pool to stock and tracks what it consumes.
            if meal_plan_preferences.mode == PlanSource.PANTRY:
                # Planning from stock is a paid feature; planning from the
                # library is not. The 402 passes through the HTTPException
                # re-raise below.
                # From the stock they cook from: a partner's or household's,
                # when they follow a shared plan.
                scope = ensure_pantry_access(db, user_id, role=payload.get('role'))

                pantry_items = db.query(PantryItemModel).filter(
                    PantryItemModel.user_id == scope.holder_id,
                    PantryItemModel.quantity_grams > 0,
                ).all()

                if not pantry_items:
                    return JSONResponse(
                        status_code=status.HTTP_200_OK,
                        content=SuggestMealPlanResponse(
                            status="warning",
                            message=(
                                "Your pantry is empty. Add what you have at home, "
                                "or generate a plan from the food library instead."
                            ),
                            payload=[]
                        ).dict()
                    )

                # The recipes come off the whole catalogue, not the filtered
                # pool: flour is an ingredient of mandazi whether or not flour
                # is something the planner would ever serve, and the pool has
                # every ingredient filtered out of it by definition.
                ledger = PantryLedger.from_items(
                    pantry_items, recipes=Recipes.from_foods(food_read_list)
                )

                # A pantry that holds flour, dry rice and raw beef is a full
                # pantry, and the ledger can now see that it is: those make
                # mandazi, pilau and ugali. What it cannot make is anything at
                # all, and that is the only case worth its own answer.
                if not ledger.usable_foods(filtered_foods):
                    return JSONResponse(
                        status_code=status.HTTP_200_OK,
                        content=SuggestMealPlanResponse(
                            status="warning",
                            message=(
                                "There is not enough in your stock to make a "
                                "meal out of yet — not of any one thing, and "
                                "not of anything you could cook. Add more of "
                                "what you have, or generate a plan from the "
                                "food library and shop for the rest."
                            ),
                            payload=[]
                        ).dict()
                    )

                result = await MealPlanHelpers.generate_from_pantry(
                    filtered_foods,
                    ledger,
                    target_calories,
                    meal_plan_preferences.body_goal,
                    weight_kg=weight_kg,
                    seed_parts=seed_parts,
                    standings=standings,
                    day_names=meal_plan_preferences.days,
                )

                return {
                    "status": "success",
                    "message": "Meal plan suggested from your home stock",
                    "payload": {
                        "id": "",
                        "members": [],
                        "meal_plan": result.days,
                        "calculated_tdee": calculated_tdee,
                        "target_calories": target_calories,
                        "source": PlanSource.PANTRY,
                        "days_covered": result.days_covered,
                        "meals_covered": result.meals_covered,
                        "meals_total": result.meals_total,
                        "fully_covered": result.fully_covered,
                        "coverage_message": result.summary(),
                        # Only Plus and up, which today is everyone who got
                        # past the pantry gate — but the flag is checked on its
                        # own so a tier can carry one without the other.
                        "shopping_list": (
                            result.shopping_list
                            if access_for(db, user_id, Feature.SHOPPING_LIST, role=payload.get('role')) == Access.FULL
                            else []
                        ),
                    }
                }

            # meal_plan is already in DayMealPlan-compatible shape:
            # [{ day, meal_plan: { breakfast, lunch, supper }, total_calories, total_macros }]
            # SelectedFood objects inside are Pydantic models — serializable directly.
            # The app can pass this payload straight to /meal_plans/add_new_plan. ✅
            meal_plan = await MealPlanHelpers.generate_user_meal_plan(
                db,
                filtered_foods,
                target_calories,
                meal_plan_preferences.body_goal,
                weight_kg=weight_kg,
                seed_parts=seed_parts,
                standings=standings,
                day_names=meal_plan_preferences.days,
            )

            return {
                "status": "success",
                "message": "Meal plan suggested successfully",
                "payload": {
                    "id": "",
                    "members": [],
                    "meal_plan": meal_plan,
                    "calculated_tdee": calculated_tdee,
                    "target_calories": target_calories,
                    "source": PlanSource.LIBRARY,
                }
            }

        except HTTPException:
            raise

        except Exception as e:
            logger.error(f"Error in suggest_meal_plan: {str(e)}", exc_info=True)
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=SuggestMealPlanResponse(
                    status="error",
                    message="Error when suggesting meal plan!",
                    payload=str(e)
                ).dict()
            )