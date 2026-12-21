import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, joinedload, selectinload

from controllers.helpers.blend_delivery import to_local
from controllers.helpers.blend_dosing import BlendDosing, normalize_goal
from controllers.helpers.blend_notifications import notify, streak_hit_message
from controllers.helpers.blend_streak import (
    StreakStatus,
    streak_status,
    week_key,
    week_start,
    weekly_target,
)
from controllers.helpers.blend_nutrition import (
    allergen_union,
    dominant_macro,
    macro_amount,
    total_nutrition,
)
from controllers.helpers.blend_substitutions import (
    SWAPS,
    BlendSubstitutions,
    avoidance_set,
)
from controllers.helpers.dietary_needs import FIELDS, DietaryNeeds, save_needs, saved_needs
from models.athlete_profile_model import AthleteProfileModel
from models.blend_log_model import BlendLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.pantry_item_model import PantryItemModel
from controllers.helpers.pantry_scope import pantry_scope
from models.user_metrics_model import UserMetricsModel
from schemas.athlete_schema import (
    AdminCreateBlendRequest,
    AdminDeleteBlendRequest,
    AthleteProfileSaveRequest,
    BlendLogAddRequest,
    PrescribeBlendRequest,
)
from utils.enums import BlendSlot

logger = logging.getLogger(__name__)

BLEND_ROLE = "blend"

# Weight of the reference athlete, used when a user has not recorded metrics.
DEFAULT_WEIGHT_KG = 70.0

# How a stated session length in minutes maps onto the dosing bands.
SHORT_SESSION_MINUTES = 45
LONG_SESSION_MINUTES = 90


def _advisory(message: str) -> JSONResponse:
    """A request understood and deliberately answered with nothing.

    Distinct from an error: the athlete asked a fair question and the honest
    answer is "not this, and here is why". Carried on HTTP 200 so the client
    shows the reason rather than a failure.
    """
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "warning", "message": message, "payload": None},
    )


def _failure(message: str, code: int = status.HTTP_500_INTERNAL_SERVER_ERROR, payload=None):
    return JSONResponse(
        status_code=code,
        content={"status": "error", "message": message, "payload": payload},
    )


@dataclass
class AthleteInputs:
    """Everything about a person that changes what they are handed."""

    user_id: str = ""
    weight_kg: float = DEFAULT_WEIGHT_KG
    body_goal: str = "MAINTENANCE"
    training_focus: str = "general"
    session_duration: str = "normal"
    allergies: List[str] = field(default_factory=list)
    medical_conditions: List[str] = field(default_factory=list)
    dietary_restrictions: List[str] = field(default_factory=list)

    @property
    def avoid(self):
        return avoidance_set(
            self.allergies, self.dietary_restrictions, self.medical_conditions
        )


@dataclass
class Serving:
    """One blend, sized and made safe for one athlete."""

    blend: FoodModel
    slot: str
    scale: float
    kcal: float
    macros: Dict[str, Dict[str, Any]]
    ingredients: List[Dict[str, Any]]
    warnings: List[str]


class AthleteController:
    """Athlete-0 profiles, prescribing, logging, and blend administration."""

    # ── Profile ──────────────────────────────────────────────────────────────

    @staticmethod
    def _profile_payload(profile: AthleteProfileModel, needs: DietaryNeeds) -> Dict[str, Any]:
        return {
            "id": profile.id,
            "training_focus": profile.training_focus,
            "sessions_per_week": profile.sessions_per_week,
            "typical_session_minutes": profile.typical_session_minutes,
            "preferred_slots": profile.preferred_slots or [],
            "body_goal": profile.body_goal,
            "allergies": needs.allergies,
            "medical_conditions": needs.medical_conditions,
            "dietary_restrictions": needs.dietary_restrictions,
            "training_time": (
                profile.training_time.strftime("%H:%M") if profile.training_time else None
            ),
            "training_days": profile.training_days or [],
            "blend_reminders_enabled": profile.blend_reminders_enabled,
            "is_active": profile.is_active,
        }

    def get_profile(self, db: Session, current_user: dict):
        try:
            profile = self._load_profile(db, current_user["user_id"])
            if not profile:
                return {
                    "status": "success",
                    "message": "No athlete profile set yet.",
                    "payload": None,
                }

            return {
                "status": "success",
                "message": "Athlete profile retrieved successfully.",
                "payload": self._profile_payload(profile, saved_needs(db, current_user["user_id"])),
            }
        except Exception as e:
            logger.error(f"Error in get_profile: {e}", exc_info=True)
            return _failure(str(e))

    def save_profile(
        self, db: Session, request: AthleteProfileSaveRequest, current_user: dict
    ):
        try:
            user_id = current_user["user_id"]
            profile = self._load_profile(db, user_id)

            values = {
                "training_focus": request.training_focus.value,
                "sessions_per_week": request.sessions_per_week,
                "typical_session_minutes": request.typical_session_minutes,
                "preferred_slots": [slot.value for slot in request.preferred_slots],
                # Already the canonical name — the schema normalises whichever
                # spelling arrived.
                "body_goal": request.body_goal,
                "training_time": request.training_time,
                "training_days": [d.value for d in request.training_days],
                "blend_reminders_enabled": request.blend_reminders_enabled,
                "is_active": request.is_active,
            }

            # Kept apart from the profile, because anyone may have them. Someone
            # setting up Athlete-0 for the first time was shown an empty form,
            # so what it leaves out was never seen, let alone removed.
            save_needs(db, user_id, add=profile is None, **{
                name: [value.value for value in getattr(request, name)]
                for name in FIELDS if name in request.model_fields_set
            })

            if profile:
                for key, value in values.items():
                    setattr(profile, key, value)
            else:
                profile = AthleteProfileModel(
                    id=str(uuid.uuid4()), user_id=user_id, **values
                )
                db.add(profile)

            db.commit()
            db.refresh(profile)

            return {
                "status": "success",
                "message": "Athlete profile saved successfully.",
                "payload": self._profile_payload(profile, saved_needs(db, user_id)),
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in save_profile: {e}", exc_info=True)
            return _failure(str(e))

    @staticmethod
    def _load_profile(db: Session, user_id: str) -> Optional[AthleteProfileModel]:
        return (
            db.query(AthleteProfileModel)
            .filter(AthleteProfileModel.user_id == user_id)
            .first()
        )

    # ── Reading the athlete ──────────────────────────────────────────────────

    def _gather_inputs(
        self,
        db: Session,
        user_id: str,
        session_duration_override: Optional[str] = None,
    ) -> AthleteInputs:
        """Assemble the health picture a prescription is built from.

        Everything comes off what is saved rather than the request, so a
        client that forgets to send an allergy cannot be served one.
        """
        profile = self._load_profile(db, user_id)

        metrics = (
            db.query(UserMetricsModel)
            .filter(
                UserMetricsModel.user_id == user_id,
                UserMetricsModel.is_current == True,  # noqa: E712
            )
            .first()
        )

        inputs = AthleteInputs(
            user_id=user_id,
            weight_kg=(metrics.weight_kg if metrics else DEFAULT_WEIGHT_KG),
            **asdict(saved_needs(db, user_id)),
        )

        if profile:
            inputs.body_goal = normalize_goal(profile.body_goal)
            inputs.training_focus = profile.training_focus or "general"
            inputs.session_duration = self._duration_band(
                profile.typical_session_minutes
            )

        if session_duration_override:
            inputs.session_duration = session_duration_override

        return inputs

    @staticmethod
    def _duration_band(minutes: Optional[int]) -> str:
        """Turn a stated session length into the band dosing understands."""
        if not minutes:
            return "normal"
        if minutes < SHORT_SESSION_MINUTES:
            return "short"
        if minutes > LONG_SESSION_MINUTES:
            return "long"
        return "normal"

    # ── Building a serving ───────────────────────────────────────────────────

    @staticmethod
    def _load_blend(db: Session, *, name: str = None, food_id: str = None):
        query = db.query(FoodModel).options(
            joinedload(FoodModel.calories),
            selectinload(FoodModel.ingredients).joinedload(
                FoodIngredientModel.ingredient
            ).joinedload(FoodModel.calories),
        )
        if food_id:
            query = query.filter(FoodModel.id == food_id, FoodModel.role == BLEND_ROLE)
        else:
            query = query.filter(FoodModel.name == name, FoodModel.role == BLEND_ROLE)
        return query.first()

    @staticmethod
    def _substitution_candidates(db: Session) -> Dict[str, FoodModel]:
        """Every food a swap might reach for, by name.

        Loaded in one query so a swap can be checked for safety before it is
        chosen, rather than discovering afterwards that the dairy-free
        replacement was made of milk.
        """
        names = {
            candidate
            for groups in SWAPS.values()
            for group in groups
            for candidate, _ in group
        }
        if not names:
            return {}

        found = (
            db.query(FoodModel)
            .options(joinedload(FoodModel.calories))
            .filter(FoodModel.name.in_(names))
            .all()
        )
        return {food.name: food for food in found}

    def _build_serving(
        self,
        db: Session,
        blend: FoodModel,
        slot: str,
        inputs: AthleteInputs,
    ):
        """Size a blend for one athlete and make its contents safe.

        Returns a `Serving`, or a JSONResponse when the honest answer is to
        prescribe nothing.
        """
        candidates = self._substitution_candidates(db)

        recipe = [
            {
                "name": edge.ingredient.name,
                "food_id": edge.ingredient_id,
                "grams": edge.grams_per_reference,
                "optional": edge.optional,
                "allergens": edge.ingredient.allergens or [],
            }
            for edge in blend.ingredients
        ]

        if not recipe:
            return _failure(
                f"{blend.name} has no ingredients recorded, so it cannot be prescribed.",
                status.HTTP_409_CONFLICT,
            )

        adjusted, warnings = BlendSubstitutions.apply(
            recipe,
            inputs.avoid,
            {name: (food.allergens or []) for name, food in candidates.items()},
            conditions=inputs.medical_conditions,
        )

        if not adjusted:
            return _advisory(
                f"Nothing in {blend.name} survives your allergies and restrictions. "
                "Your meal plan still covers you — Athlete-0 has nothing safe to add here."
            )

        by_name = {**candidates, **{item["name"]: None for item in adjusted}}
        for edge in blend.ingredients:
            by_name[edge.ingredient.name] = edge.ingredient

        missing = [name for name, food in by_name.items() if food is None]
        if missing:
            resolved = (
                db.query(FoodModel)
                .options(joinedload(FoodModel.calories))
                .filter(FoodModel.name.in_(missing))
                .all()
            )
            by_name.update({food.name: food for food in resolved})

        unresolved = [item["name"] for item in adjusted if not by_name.get(item["name"])]
        if unresolved:
            logger.error(
                "Blend %s references foods missing from the library: %s",
                blend.name,
                unresolved,
            )
            return _failure(
                "Part of this blend is missing from the food library. "
                "It cannot be prescribed until that is fixed.",
                status.HTTP_409_CONFLICT,
            )

        scale, clamp_warning = BlendDosing.compute_scaling_factor(
            inputs.weight_kg, inputs.session_duration, inputs.body_goal
        )
        if clamp_warning:
            warnings.append(clamp_warning)

        served = [
            (by_name[item["name"]], round(item["grams"] * scale, 1))
            for item in adjusted
        ]
        kcal, macros = total_nutrition(served)
        protein_g = macro_amount(macros, "protein")

        allowed, refusal = BlendSubstitutions.check_medical_suitability(
            inputs.medical_conditions, protein_g
        )
        if not allowed:
            return _advisory(refusal)

        shortfall = BlendSubstitutions.protein_shortfall_warning(
            slot, protein_g, inputs.weight_kg
        )
        if shortfall:
            warnings.append(shortfall)

        warnings.extend(
            BlendSubstitutions.advisories(inputs.medical_conditions, adjusted)
        )

        stock = self._pantry_grams(db, inputs.user_id, [f.id for f, _ in served])
        ingredients = [
            {
                "name": item["name"],
                "food_id": food.id,
                "grams_scaled": grams,
                "optional": item.get("optional", False),
                "substituted": item.get("substituted", False),
                "in_pantry": stock.get(food.id, 0.0) >= grams,
                "perishable": bool(food.is_perishable),
                "sealed_separately": bool(food.sealed_separately),
            }
            for item, (food, grams) in zip(adjusted, served)
        ]

        return Serving(
            blend=blend,
            slot=slot,
            scale=scale,
            kcal=kcal,
            macros=macros,
            ingredients=ingredients,
            warnings=warnings,
        )

    @staticmethod
    def _pantry_grams(
        db: Session, user_id: str, food_ids: Sequence[str]
    ) -> Dict[str, float]:
        """How much of each ingredient this athlete already has at home."""
        if not food_ids:
            return {}

        items = (
            db.query(PantryItemModel)
            .filter(
                # The shared kitchen, when they cook from someone else's plan.
                PantryItemModel.user_id == pantry_scope(db, user_id).holder_id,
                PantryItemModel.food_id.in_(list(food_ids)),
            )
            .all()
        )
        return {item.food_id: item.quantity_grams for item in items}

    # ── Prescribing ──────────────────────────────────────────────────────────

    def prescribe_blend(
        self, db: Session, request: PrescribeBlendRequest, current_user: dict
    ):
        try:
            user_id = current_user["user_id"]
            slot = request.slot.value
            override = (
                request.session_duration.value if request.session_duration else None
            )
            inputs = self._gather_inputs(db, user_id, override)

            blend_name = BlendDosing.select_blend_name(
                slot, inputs.training_focus, inputs.body_goal
            )
            if blend_name is None:
                return _advisory(BlendDosing.NO_PRE_WORKOUT_MESSAGE)

            blend = self._load_blend(db, name=blend_name)
            if not blend:
                logger.error("Blend %s is missing from the library.", blend_name)
                return _failure(
                    "That blend is not available yet.", status.HTTP_404_NOT_FOUND
                )

            serving = self._build_serving(db, blend, slot, inputs)
            if isinstance(serving, JSONResponse):
                return serving

            return {
                "status": "success",
                "message": f"Prescribed {blend.name} for your {slot}-session slot.",
                "payload": self._serving_payload(serving),
            }
        except Exception as e:
            logger.error(f"Error in prescribe_blend: {e}", exc_info=True)
            return _failure(str(e))

    @staticmethod
    def _serving_payload(serving: Serving) -> Dict[str, Any]:
        return {
            "blend_food_id": serving.blend.id,
            "blend_name": serving.blend.name,
            "swahili_translation": serving.blend.swahili_name or "",
            "description": serving.blend.description or "",
            "slot": serving.slot,
            "scale": serving.scale,
            "total_kcal": serving.kcal,
            "macros": serving.macros,
            "ingredients": serving.ingredients,
            "warnings": serving.warnings,
            # So the app can offer the same blend as a delivered kit.
            "kit_price": (
                float(serving.blend.kit_price) if serving.blend.kit_price is not None else None
            ),
        }

    def get_catalogue(self, db: Session, current_user: dict):
        try:
            inputs = self._gather_inputs(db, current_user["user_id"])
            avoid = inputs.avoid

            blends = (
                db.query(FoodModel)
                .options(
                    joinedload(FoodModel.calories),
                    selectinload(FoodModel.ingredients).joinedload(
                        FoodIngredientModel.ingredient
                    ),
                )
                .filter(FoodModel.role == BLEND_ROLE)
                .order_by(FoodModel.name)
                .all()
            )
            candidates = {
                name: (food.allergens or [])
                for name, food in self._substitution_candidates(db).items()
            }

            payload = []
            for blend in blends:
                recipe = [
                    {
                        "name": edge.ingredient.name,
                        "allergens": edge.ingredient.allergens or [],
                    }
                    for edge in blend.ingredients
                ]
                needs_swap, adaptable = BlendSubstitutions.adaptability(
                    recipe, avoid, candidates
                )

                # Only a blend that cannot be adapted at all is hidden. One that
                # merely clashes is listed and marked, because prescribing it
                # will swap the offending ingredient out.
                if needs_swap and not adaptable:
                    continue

                payload.append(
                    {
                        "food_id": blend.id,
                        "name": blend.name,
                        "swahili_translation": blend.swahili_name or "",
                        "description": blend.description or "",
                        "image_url": blend.image_url,
                        "reference_portion_grams": blend.reference_portion_grams or 400,
                        "total_kcal": float(
                            blend.calories.total if blend.calories else 0.0
                        ),
                        "macros": (blend.calories.breakdown if blend.calories else {})
                        or {},
                        "allergens": blend.allergens or [],
                        "suitable_for_conditions": blend.suitable_for_conditions or [],
                        "requires_substitution": needs_swap,
                        "kit_price": (
                            float(blend.kit_price) if blend.kit_price is not None else None
                        ),
                    }
                )

            return {
                "status": "success",
                "message": "Blend catalogue retrieved successfully.",
                "payload": payload,
            }
        except Exception as e:
            logger.error(f"Error in get_catalogue: {e}", exc_info=True)
            return _failure(str(e), payload=[])

    # ── Logging ──────────────────────────────────────────────────────────────

    def add_log(self, db: Session, request: BlendLogAddRequest, current_user: dict):
        try:
            user_id = current_user["user_id"]
            slot = request.slot.value
            override = (
                request.session_duration.value if request.session_duration else None
            )
            inputs = self._gather_inputs(db, user_id, override)

            blend = self._load_blend(db, food_id=request.blend_food_id)
            if not blend:
                return _failure("That blend was not found.", status.HTTP_404_NOT_FOUND)

            # Re-derive rather than trust the client. What is logged is what
            # the same inputs would have prescribed, so the calorie ledger the
            # meal plan reads cannot be talked down.
            serving = self._build_serving(db, blend, slot, inputs)
            if isinstance(serving, JSONResponse):
                return serving

            entry = BlendLogModel(
                id=str(uuid.uuid4()),
                user_id=user_id,
                blend_food_id=blend.id,
                slot=slot,
                scale=serving.scale,
                consumed_at=datetime.utcnow(),
                kcal=serving.kcal,
                protein_g=macro_amount(serving.macros, "protein"),
                carbs_g=macro_amount(serving.macros, "carbohydrate"),
                fat_g=macro_amount(serving.macros, "fat"),
                fiber_g=macro_amount(serving.macros, "fiber"),
            )
            db.add(entry)

            self._spend_pantry(db, user_id, serving)
            db.commit()
            self._celebrate_streak(db, user_id)

            return {
                "status": "success",
                "message": (
                    f"Logged {blend.name} at {serving.kcal:.0f} kcal. "
                    "Your meal plan target has come down to match."
                ),
                "payload": {
                    "id": entry.id,
                    "blend_name": blend.name,
                    "slot": entry.slot,
                    "scale": entry.scale,
                    "consumed_at": entry.consumed_at.isoformat(),
                    "kcal": entry.kcal,
                    "protein_g": entry.protein_g,
                    "carbs_g": entry.carbs_g,
                    "fat_g": entry.fat_g,
                    "fiber_g": entry.fiber_g,
                },
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in add_log: {e}", exc_info=True)
            return _failure(str(e))

    @staticmethod
    def _spend_pantry(db: Session, user_id: str, serving: Serving) -> None:
        """Take what was drunk out of home stock.

        Spends the ingredients actually used, at the grams actually served —
        a swapped blend must not decrement the ingredient it replaced.
        """
        wanted = {item["food_id"]: item["grams_scaled"] for item in serving.ingredients}
        if not wanted:
            return

        held = (
            db.query(PantryItemModel)
            .filter(
                PantryItemModel.user_id == pantry_scope(db, user_id).holder_id,
                PantryItemModel.food_id.in_(list(wanted)),
            )
            .all()
        )

        for stock in held:
            stock.quantity_grams = max(
                0.0, stock.quantity_grams - wanted[stock.food_id]
            )

    # ── Streak ───────────────────────────────────────────────────────────────

    @staticmethod
    def streak(db: Session, user_id: str, now: Optional[datetime] = None) -> StreakStatus:
        """The weekly streak as of ``now``. See helpers.blend_streak for the rules."""
        today = to_local(now or datetime.utcnow()).date()
        # The longest streak worth counting back through. Older logs cannot
        # change today's answer unless every week since met its target, and two
        # years of that is a streak that can afford to be capped.
        since = datetime.combine(week_start(today) - timedelta(weeks=104), datetime.min.time())
        rows = (
            db.query(BlendLogModel.consumed_at)
            .filter(BlendLogModel.user_id == user_id, BlendLogModel.consumed_at >= since)
            .all()
        )
        profile = (
            db.query(AthleteProfileModel.sessions_per_week)
            .filter(AthleteProfileModel.user_id == user_id)
            .first()
        )
        target = weekly_target(profile.sessions_per_week if profile else None)
        return streak_status((to_local(r.consumed_at).date() for r in rows), target, today)

    def _celebrate_streak(self, db: Session, user_id: str) -> None:
        """Push once the week's target is met. Once a week, however many logs follow."""
        try:
            status_now = self.streak(db, user_id)
            if status_now.met_this_week:
                notify(
                    db, user_id, "streak_week",
                    week_key(to_local(datetime.utcnow()).date()),
                    streak_hit_message(status_now),
                )
        except Exception:
            logger.warning("Streak push failed for %s", user_id, exc_info=True)

    def get_streak(self, db: Session, current_user: dict):
        try:
            s = self.streak(db, current_user["user_id"])
            return {
                "status": "success",
                "message": (
                    f"{s.weeks}-week streak." if s.weeks else "No streak yet: hit this week's target to start one."
                ),
                "payload": {
                    "weeks": s.weeks,
                    "target": s.target,
                    "days_this_week": s.days_this_week,
                    "remaining": s.remaining,
                    "days_left": s.days_left,
                    "met_this_week": s.met_this_week,
                    "at_risk": s.at_risk,
                },
            }
        except Exception as e:
            logger.error(f"Error in get_streak: {e}", exc_info=True)
            return _failure(str(e))

    def list_logs(self, db: Session, current_user: dict):
        try:
            logs = (
                db.query(BlendLogModel)
                .options(joinedload(BlendLogModel.blend))
                .filter(BlendLogModel.user_id == current_user["user_id"])
                .order_by(BlendLogModel.consumed_at.desc())
                .limit(50)
                .all()
            )

            return {
                "status": "success",
                "message": "Blend logs retrieved successfully.",
                "payload": [
                    {
                        "id": log.id,
                        "blend_name": log.blend.name if log.blend else "Blend",
                        "slot": log.slot,
                        "scale": log.scale,
                        "consumed_at": log.consumed_at.isoformat(),
                        "kcal": log.kcal,
                        "protein_g": log.protein_g,
                        "carbs_g": log.carbs_g,
                        "fat_g": log.fat_g,
                        "fiber_g": log.fiber_g,
                    }
                    for log in logs
                ],
            }
        except Exception as e:
            logger.error(f"Error in list_logs: {e}", exc_info=True)
            return _failure(str(e), payload=[])

    # ── Administration ───────────────────────────────────────────────────────

    def admin_create_blend(
        self, db: Session, request: AdminCreateBlendRequest, current_user: dict
    ):
        try:
            if db.query(FoodModel).filter(FoodModel.name == request.name).first():
                return _failure(
                    f"A food named '{request.name}' already exists.",
                    status.HTTP_400_BAD_REQUEST,
                )

            names = [spec.ingredient_name for spec in request.ingredients]
            found = (
                db.query(FoodModel)
                .options(joinedload(FoodModel.calories))
                .filter(FoodModel.name.in_(names))
                .all()
            )
            by_name = {food.name: food for food in found}

            missing = sorted(set(names) - set(by_name))
            if missing:
                return _failure(
                    f"These ingredients are not in the library: {', '.join(missing)}.",
                    status.HTTP_404_NOT_FOUND,
                )

            self_referential = [
                spec for spec in request.ingredients if spec.ingredient_name == request.name
            ]
            if self_referential:
                return _failure(
                    "A blend cannot contain itself.", status.HTTP_400_BAD_REQUEST
                )

            items = [(by_name[s.ingredient_name], s.grams) for s in request.ingredients]
            kcal, breakdown = total_nutrition(items)
            portion = int(round(sum(s.grams for s in request.ingredients)))

            blend = FoodModel(
                id=str(uuid.uuid4()),
                name=request.name,
                swahili_name=request.swahili_translation or None,
                description=request.description or None,
                image_url=request.image_url,
                macro_nutrient=dominant_macro(breakdown),
                meal_type=MealTypeEnum.BEVERAGE,
                reference_portion_grams=portion,
                role=BLEND_ROLE,
                is_plannable=False,
                allergens=allergen_union(food for food, _ in items),
                dietary_tags=["vegetarian"],
                suitable_for_conditions=[c.value for c in request.suitable_for_conditions],
                kit_price=request.kit_price,
            )
            db.add(blend)
            db.flush()

            db.add(
                CalorieModel(
                    id=str(uuid.uuid4()),
                    food_id=blend.id,
                    total=int(round(kcal)),
                    breakdown=breakdown,
                )
            )

            for spec in request.ingredients:
                db.add(
                    FoodIngredientModel(
                        id=str(uuid.uuid4()),
                        food_id=blend.id,
                        ingredient_id=by_name[spec.ingredient_name].id,
                        grams_per_reference=spec.grams,
                        optional=spec.optional,
                    )
                )

            db.commit()
            return {
                "status": "success",
                "message": f"Created blend '{request.name}'.",
                "payload": {"blend_food_id": blend.id},
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_create_blend: {e}", exc_info=True)
            return _failure(str(e))

    def admin_delete_blend(
        self, db: Session, request: AdminDeleteBlendRequest, current_user: dict
    ):
        try:
            blend = (
                db.query(FoodModel)
                .filter(
                    FoodModel.id == request.blend_food_id,
                    FoodModel.role == BLEND_ROLE,
                )
                .first()
            )
            if not blend:
                return _failure("That blend was not found.", status.HTTP_404_NOT_FOUND)

            logged = (
                db.query(BlendLogModel)
                .filter(BlendLogModel.blend_food_id == blend.id)
                .count()
            )
            if logged:
                # The log is a nutrition record. Deleting the blend out from
                # under it would either orphan history or rewrite it.
                return _failure(
                    f"{blend.name} has been logged {logged} time(s) and cannot be deleted. "
                    "Retire it from the catalogue instead.",
                    status.HTTP_409_CONFLICT,
                )

            ordered = (
                db.query(BlendOrderModel)
                .filter(BlendOrderModel.blend_food_id == blend.id)
                .count()
            )
            if ordered:
                return _failure(
                    f"{blend.name} has been ordered {ordered} time(s) and cannot be deleted. "
                    "Take it off sale instead.",
                    status.HTTP_409_CONFLICT,
                )

            db.query(FoodIngredientModel).filter(
                FoodIngredientModel.food_id == blend.id
            ).delete(synchronize_session=False)
            db.query(CalorieModel).filter(CalorieModel.food_id == blend.id).delete(
                synchronize_session=False
            )
            db.delete(blend)
            db.commit()

            return {
                "status": "success",
                "message": "Blend deleted successfully.",
                "payload": None,
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Error in admin_delete_blend: {e}", exc_info=True)
            return _failure(str(e))
