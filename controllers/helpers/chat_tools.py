"""What the assistant is allowed to reach, and how.

Every tool here is a thin adapter over a controller that already exists and
already validates its own input. The model proposes; the controller decides. No
business rule lives in this file, and none should — the moment a tool starts
computing something rather than delegating it, there are two implementations of
that rule and one of them is the one nobody tests.

Two absences are deliberate:

* Nothing reaches ``blend_dosing``. Athlete-zero prescriptions are numbers with
  a body on the other end of them; they are returned verbatim from the
  deterministic helper by the athlete routes, never composed by a model.
* Nothing writes a meal plan of its own, or without being told to.
  ``suggest_meal_plan`` calls the scorer, and saving it or swapping a dish is
  only an offer (``pending_changes``) until the user answers in a later message.

Tool results are trimmed before they go back to the model — see ``_compact``.
A full pantry serialisation is mostly fields the model cannot act on, and every
one of them is billed on the next turn.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from controllers.new_meal_plan_controller import MealPlanController
from controllers.pantry_controller import PantryController
from controllers.user_metrics_controller import UserMetricsController
from controllers.helpers.chat_preparation import write_preparation_instructions
from controllers.helpers import pending_changes, plan_choice, plan_edits
from controllers.helpers.dietary_needs import FIELDS, dietary_needs, save_needs, saved_needs
from controllers.helpers.feature_access import Feature, access_for, is_admin, is_allowed, locked_message
from controllers.helpers.food_search import search_foods as find_foods
from controllers.helpers.local_time import WEEK, days_from_today
from controllers.helpers.shopping_list import shopping_list
from controllers.household_controller import FAMILY
from controllers.meal_plan_share_controller import shared_week
from models.food_feedback_model import FeedbackSignal
from models.food_model import FoodModel
from models.user_model import UserModel
from schemas.meal_plan_schema import (
    DayMealPlan,
    FoodFeedbackRequest,
    MealPlanCreate,
    MealPlanPreferences,
    MealPlanUpdate,
    PlanSource,
)
from schemas.pantry_schema import (
    PantryAddRequest,
    PantryItemRemove,
    PantryItemUpsert,
)
from utils.enums import BodyGoal, DietaryRestriction, FoodAllergy, MedicalDietaryCondition

logger = logging.getLogger(__name__)

pantry_controller = PantryController()
meal_plan_controller = MealPlanController()
metrics_controller = UserMetricsController()


@dataclass
class ToolContext:
    """Everything a tool needs to act as this user.

    Both credentials are carried because the controllers disagree about which
    they want: the pantry and feedback methods take ``current_user``, while the
    meal-plan reads and writes still parse an ``Authorization`` header
    themselves. Passing both here is honest about that; the alternative is
    reconstructing a bearer token inside the adapter, which would outlive the
    inconsistency it papers over.
    """

    db: Session
    current_user: dict
    authorization: str
    # One per message from the user. A change offered in a turn cannot be
    # carried out in it.
    turn_id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass
class ToolOutcome:
    """A tool's answer, split by audience.

    ``result`` is for the model and is billed. ``summary`` is for the person and
    is rendered as a chip. They are different sentences on purpose — the model
    needs food ids, the user needs to know their rice was counted.
    """

    result: Any
    summary: str
    ok: bool = True
    pantry: Optional[list] = None
    meal_plan: Optional[dict] = None
    # The feature_access.Feature value this call was refused for, if any.
    locked_feature: Optional[str] = None
    # Set when the tool offered a change and is waiting to be told to make it.
    pending_change: Optional[dict] = None


def _refused(message: str) -> ToolOutcome:
    return ToolOutcome(result={"ok": False, "message": message}, summary=message, ok=False)


ToolFn = Callable[..., Awaitable[ToolOutcome]]

# Fields worth spending tokens on. An image url and a pair of timestamps cost
# roughly as much as the rest of the item put together and cannot inform a
# single decision the assistant makes.
_PANTRY_FIELDS = (
    "food_id",
    "food_name",
    "role",
    "is_plannable",
    "quantity_grams",
    "unit",
    "days_until_expiry",
)


def _compact(items: list, fields: tuple[str, ...]) -> list[dict]:
    out = []
    for item in items:
        raw = item if isinstance(item, dict) else item.dict()
        out.append({k: raw.get(k) for k in fields if raw.get(k) is not None})
    return out


def _unwrap(response: Any) -> tuple[bool, str, Any]:
    """Normalise whatever a controller returned into (ok, message, payload).

    Controllers answer with a Pydantic response model on success and a
    ``JSONResponse`` on failure. A tool must not care which — it has to hand the
    model something either way, because a swallowed error becomes an assistant
    confidently reporting a write that never happened.
    """
    body = getattr(response, "body", None)
    if body is not None:
        try:
            parsed = json.loads(body)
        except (ValueError, TypeError):
            return False, "That did not work.", None
        return (
            parsed.get("status") == "success",
            parsed.get("message", ""),
            parsed.get("payload"),
        )

    data = response.dict() if hasattr(response, "dict") else dict(response)
    return (
        data.get("status") == "success",
        data.get("message", ""),
        data.get("payload"),
    )


# --------------------------------------------------------------------------
# Pantry
# --------------------------------------------------------------------------


async def get_pantry(ctx: ToolContext) -> ToolOutcome:
    ok, message, payload = _unwrap(pantry_controller.get_pantry(ctx.db, ctx.current_user))
    items = payload if isinstance(payload, list) else []
    return ToolOutcome(
        result={"items": _compact(items, _PANTRY_FIELDS)},
        summary=message or f"Read {len(items)} items",
        ok=ok,
    )


async def add_pantry_items(
    ctx: ToolContext, items: list[dict], replace: bool = False
) -> ToolOutcome:
    request = PantryAddRequest(
        items=[PantryItemUpsert(**item) for item in items],
        replace=replace,
    )
    ok, message, payload = _unwrap(
        pantry_controller.add_items(ctx.db, request, ctx.current_user)
    )
    stock = payload if isinstance(payload, list) else []

    if not ok:
        return ToolOutcome(result={"ok": False, "message": message}, summary=message, ok=False)

    # The controller saves what it recognises and still answers "success", so
    # what was saved is read from the stock and not from the request.
    in_stock = {row["food_id"]: row["food_name"] for row in _compact(stock, _PANTRY_FIELDS)}
    asked = list(dict.fromkeys(item["food_id"] for item in items))
    saved = [in_stock[food_id] for food_id in asked if food_id in in_stock]
    unknown = [food_id for food_id in asked if food_id not in in_stock]

    result = {"ok": bool(saved), "message": message, "items": _compact(stock, _PANTRY_FIELDS)}
    if unknown:
        result["unrecognised_food_ids"] = unknown
        result["message"] += ". Find the right food_id with search_foods."

    verb = "Corrected" if replace else "Added"
    names = ", ".join(saved[:3]) + (f" and {len(saved) - 3} more" if len(saved) > 3 else "")
    missed = f"{len(unknown)} food(s) not recognised"
    if not saved:
        summary = f"Nothing was saved: {missed}"
    else:
        summary = f"{verb} {names}" + (f"; {missed}" if unknown else "")

    return ToolOutcome(result=result, summary=summary, ok=bool(saved), pantry=stock)


async def remove_pantry_item(ctx: ToolContext, food_id: str) -> ToolOutcome:
    ok, message, payload = _unwrap(
        pantry_controller.remove_item(ctx.db, PantryItemRemove(food_id=food_id), ctx.current_user)
    )
    stock = payload if isinstance(payload, list) else []
    return ToolOutcome(
        result={"ok": ok, "message": message, "items": _compact(stock, _PANTRY_FIELDS)},
        summary=message or "Removed from your stock",
        ok=ok,
        pantry=stock if ok else None,
    )


# --------------------------------------------------------------------------
# Meal plan
# --------------------------------------------------------------------------


def _plain_days(days: list) -> list[dict]:
    """Days as plain JSON, whether they came from the planner or the database."""
    return [DayMealPlan.model_validate(day).model_dump(mode="json") for day in days]


def _brief_plan(days: list[dict]) -> list[dict]:
    """A plan as the model needs it: what, how much, and the id to act on."""
    return [
        {
            "day": day["day"],
            "total_kcal": day["total_calories"],
            "total_macros": day["total_macros"],
            **{
                meal: [
                    {
                        "food_id": dish["id"],
                        "food_name": dish["name"],
                        "grams": dish["grams"],
                        "kcal": dish["total_calories"],
                    }
                    for dish in dishes
                ]
                for meal, dishes in day["meal_plan"].items()
            },
        }
        for day in days
    ]


def _plan_in_use(ctx: ToolContext) -> tuple[Any, list[dict], Optional[str]]:
    """The plan this person follows, its days, and its owner's name if not theirs."""
    user_id = str(ctx.current_user["user_id"])
    plan = plan_choice.active_plan(ctx.db, user_id)
    if plan is None:
        return None, [], None
    if str(plan.user_id) == user_id:
        _, _, payload = _unwrap(meal_plan_controller.get_user_meal_plan(ctx.db, ctx.authorization))
        return plan, _plain_days(payload["meal_plan"]), None
    owner = ctx.db.get(UserModel, str(plan.user_id))
    return plan, _plain_days(shared_week(ctx.db, plan)), owner.username if owner else "someone else"


async def get_meal_plan(ctx: ToolContext) -> ToolOutcome:
    plan, days, owner = _plan_in_use(ctx)
    if plan is None:
        return _refused("There is no saved meal plan yet.")
    result = {"plan_type": plan.plan_type or "PERSONAL", "days": _brief_plan(days)}
    if owner:
        result["shared_by"] = owner
    return ToolOutcome(result=result, summary="Read your meal plan")


async def suggest_meal_plan(
    ctx: ToolContext,
    body_goal: str,
    days: int = 7,
    calorie_target: Optional[float] = None,
    allergies: Optional[list[str]] = None,
    dietary_restrictions: Optional[list[str]] = None,
    medical_conditions: Optional[list[str]] = None,
    source: str = PlanSource.LIBRARY.value,
) -> ToolOutcome:
    if not 1 <= days <= 7:
        return _refused("The planner covers 1 to 7 days.")

    needs = asdict(dietary_needs(
        ctx.db, ctx.current_user["user_id"], allergies, dietary_restrictions, medical_conditions
    ))
    target = (
        {} if calorie_target is None
        else {"daily_calorie_target": round(calorie_target), "use_calculated_tdee": False}
    )
    preferences = MealPlanPreferences(
        body_goal=body_goal,
        mode=source,
        # A whole week keeps the planner's own order; for fewer, the days
        # someone means are the ones coming up.
        days=None if days == 7 else days_from_today(days),
        **needs,
        **target,
    )
    ok, message, payload = _unwrap(
        await meal_plan_controller.suggest_meal_plan(preferences, ctx.db, ctx.authorization)
    )
    if not ok:
        return _refused(message)

    planned = _plain_days(payload["meal_plan"])
    result = {
        "ok": True,
        "target_calories": payload["target_calories"],
        "avoided_for": needs,
        "days": _brief_plan(planned),
    }
    if source == PlanSource.PANTRY.value:
        result["coverage"] = payload["coverage_message"]
        result["to_buy"] = payload["shopping_list"]

    # A plan with nothing on it is an answer about the pantry, not one to save.
    pending = None
    if any(dishes for day in planned for dishes in day["meal_plan"].values()):
        named = "the whole week" if days == 7 else ", ".join(day["day"] for day in planned)
        pending = _offer(
            ctx, pending_changes.SAVE_PLAN, f"Save the suggested plan for {named}", {"days": planned}
        )
        result["not_saved_yet"] = "Ask whether to save it."
    return ToolOutcome(
        result=result,
        summary=f"Drew up a {len(planned)}-day plan",
        meal_plan={**payload, "meal_plan": planned},
        pending_change=pending,
    )


def _offer(ctx: ToolContext, kind: str, summary: str, details: dict) -> dict:
    change = pending_changes.offer(
        ctx.db, ctx.current_user["user_id"], ctx.turn_id, kind, summary, details
    )
    return {"id": change.change_id, "kind": kind, "summary": change.summary}


def _own_personal_plan(ctx: ToolContext):
    """The caller's own plan if it is one the assistant may edit.

    Family plans are filtered for everyone's allergies by the household planner.
    Nothing here knows about the others, so those are left to their own screen.
    """
    plan = plan_choice.own_plan(ctx.db, ctx.current_user["user_id"])
    if plan is not None and plan.plan_type == FAMILY:
        raise plan_edits.CannotEdit(
            "Your saved plan is a family plan. Change it on the Family screen, "
            "which checks everyone's allergies."
        )
    return plan


async def offer_food_swap(
    ctx: ToolContext,
    day: str,
    meal: str,
    food_id: str,
    new_food_id: str,
    allergies: Optional[list[str]] = None,
) -> ToolOutcome:
    needs = dietary_needs(ctx.db, ctx.current_user["user_id"], allergies)
    new_food = ctx.db.get(FoodModel, new_food_id)
    try:
        own = _own_personal_plan(ctx)
        plan, days, owner = _plan_in_use(ctx)
        if plan is None:
            raise plan_edits.CannotEdit("There is no saved meal plan yet.")
        if own is None or plan.id != own.id:
            raise plan_edits.CannotEdit(f"This is {owner}'s plan. Change it on the meal plan screen.")
        plan_edits.check_swap(new_food, needs)
        _, old, new = plan_edits.swap(days, day, meal, food_id, new_food)
    except plan_edits.CannotEdit as reason:
        return _refused(str(reason))

    summary = f"Swap {old['name']} for {new['name']} ({new['grams']:.0f} g), {day} {meal}"
    pending = _offer(ctx, pending_changes.SWAP_FOOD, summary, {
        "day": day, "meal": meal, "food_id": food_id, "new_food_id": new_food_id,
        "allergies": needs.allergies,
    })
    result = {
        "ok": True,
        "not_saved_yet": "Ask whether to make this swap.",
        "old": {"food_name": old["name"], "grams": old["grams"], "kcal": old["total_calories"]},
        "new": {"food_name": new["name"], "grams": new["grams"], "kcal": new["total_calories"]},
    }
    unmet = sorted(set(needs.dietary_restrictions) - set(new_food.dietary_tags or []))
    if unmet:
        result["warning"] = f"{new['name']} is not marked as {', '.join(unmet)}. Tell the user."
    return ToolOutcome(result=result, summary=summary, pending_change=pending)


async def apply_pending_change(ctx: ToolContext, change_id: str) -> ToolOutcome:
    user_id = ctx.current_user["user_id"]
    change = pending_changes.waiting(ctx.db, user_id)
    if change is None or change.change_id != change_id:
        return _refused("That change is no longer on offer. Offer it again.")
    if change.turn_id == ctx.turn_id:
        return ToolOutcome(
            result={"ok": False, "message": "The user has not answered yet. Ask them first."},
            summary="Waiting for your answer",
            ok=False,
        )

    try:
        plan = _own_personal_plan(ctx)
        week = []
        if plan is not None:
            _, _, payload = _unwrap(
                meal_plan_controller.get_user_meal_plan(ctx.db, ctx.authorization)
            )
            week = _plain_days(payload["meal_plan"])

        # Worked out again from the plan as it is now, which may have been
        # edited in the app since the offer was made.
        details = change.details
        if change.kind == pending_changes.SAVE_PLAN:
            week = plan_edits.with_days(week, details["days"])
        else:
            new_food = ctx.db.get(FoodModel, details["new_food_id"])
            plan_edits.check_swap(new_food, dietary_needs(ctx.db, user_id, details["allergies"]))
            week, _, _ = plan_edits.swap(
                week, details["day"], details["meal"], details["food_id"], new_food
            )
    except plan_edits.CannotEdit as reason:
        return _refused(str(reason))

    done = change.summary
    if plan is None:
        response = meal_plan_controller.create_meal_plan(
            MealPlanCreate(meal_plan=week), ctx.db, ctx.authorization
        )
    else:
        response = meal_plan_controller.update_user_meal_plan(
            ctx.db, MealPlanUpdate(meal_plan=week), ctx.authorization
        )
    ok, message, saved = _unwrap(response)
    if not ok:
        return _refused(message)

    pending_changes.withdraw(ctx.db, user_id)
    result = {"ok": True, "done": done}
    in_use = plan_choice.active_plan(ctx.db, user_id)
    if in_use is not None and str(in_use.user_id) != str(user_id):
        result["note"] = "They currently follow a shared plan. This changed their own plan, not that one."
    return ToolOutcome(result=result, summary=f"Done: {done}", meal_plan=saved)


async def get_shopping_list(ctx: ToolContext, days: int = 7) -> ToolOutcome:
    if not 1 <= days <= 7:
        return _refused("A plan covers 1 to 7 days.")
    plan, week, _ = _plan_in_use(ctx)
    if plan is None:
        return _refused("There is no saved meal plan to shop for yet.")
    wanted = days_from_today(days)
    planned = [day for day in week if day["day"] in wanted]
    lines = shopping_list(ctx.db, ctx.current_user["user_id"], planned)
    return ToolOutcome(
        result={"for_days": [day["day"] for day in planned], "to_buy": lines},
        summary=f"Listed {len(lines)} thing(s) to buy" if lines else "Nothing to buy",
    )


async def record_food_feedback(ctx: ToolContext, food_id: str, signal: str) -> ToolOutcome:
    ok, message, _ = _unwrap(
        meal_plan_controller.submit_food_feedback(
            ctx.db, FoodFeedbackRequest(food_id=food_id, signal=signal), ctx.current_user
        )
    )
    return ToolOutcome(
        result={"ok": ok, "message": message},
        summary=message or "Noted",
        ok=ok,
    )


# --------------------------------------------------------------------------
# Metrics and preparation
# --------------------------------------------------------------------------


async def get_user_metrics(ctx: ToolContext) -> ToolOutcome:
    ok, message, payload = _unwrap(
        metrics_controller.get_current_user_metrics(ctx.db, ctx.authorization)
    )
    return ToolOutcome(
        result=payload if ok else {"ok": False, "message": message},
        summary=message or "Read your metrics",
        ok=ok,
    )


async def save_dietary_needs(
    ctx: ToolContext,
    allergies: Optional[list[str]] = None,
    dietary_restrictions: Optional[list[str]] = None,
    medical_conditions: Optional[list[str]] = None,
) -> ToolOutcome:
    """Adds only. A misheard sentence must not be able to delete an allergy."""
    user_id = ctx.current_user["user_id"]
    # The enums are the check: nothing in the catalogue matches any other word,
    # so storing one would look like protection and be none.
    given = {
        "allergies": [FoodAllergy(value).value for value in allergies or []],
        "dietary_restrictions": [DietaryRestriction(value).value for value in dietary_restrictions or []],
        "medical_conditions": [MedicalDietaryCondition(value).value for value in medical_conditions or []],
    }
    before = asdict(saved_needs(ctx.db, user_id))
    new = [value for name in FIELDS for value in given[name] if value not in before[name]]
    if new:
        try:
            save_needs(ctx.db, user_id, add=True, **given)
            ctx.db.commit()
        except Exception:
            ctx.db.rollback()
            raise
    named = ", ".join(value.replace("_", " ") for value in new)
    return ToolOutcome(
        result={"ok": True, "saved": asdict(saved_needs(ctx.db, user_id))},
        summary=f"Saved to your dietary needs: {named}" if new else "Already in your dietary needs",
    )


async def get_preparation_instructions(ctx: ToolContext, foods: list[str]) -> ToolOutcome:
    """Write cooking steps for a set of foods.

    The one tool that generates rather than delegates, and the only reason the
    old ``/genai`` endpoints existed. It runs on the small fast model: this is
    bulk prose with a checkable shape, and running it separately keeps a long
    recipe out of the orchestrating model's context.
    """
    try:
        text = await write_preparation_instructions(foods)
    except Exception:
        logger.exception("Preparation instructions failed")
        return ToolOutcome(
            result={"ok": False, "message": "Could not write the instructions."},
            summary="Could not write the instructions",
            ok=False,
        )

    return ToolOutcome(
        result={"instructions": text},
        summary=f"Wrote instructions for {', '.join(foods[:3])}",
        ok=True,
    )


# --------------------------------------------------------------------------
# The food library
# --------------------------------------------------------------------------


async def search_foods(ctx: ToolContext, queries: list[str]) -> ToolOutcome:
    found = find_foods(ctx.db, queries)
    missing = [query for query, foods in found.items() if not foods]
    summary = f"Looked up {', '.join(queries[:3])}"
    if missing:
        summary += f"; no match for {', '.join(missing[:3])}"
    return ToolOutcome(result={"matches": found}, summary=summary)


# --------------------------------------------------------------------------
# The surface the model sees
# --------------------------------------------------------------------------

# Ordering is fixed rather than incidental. Groq prices cached input at half
# rate on the models that support it, and the cache is keyed on the leading
# bytes of the request — so reshuffling this list on a deploy quietly doubles
# the input cost of every conversation and reports nothing.
def _any_of(values, description: str) -> dict:
    return {
        "type": "array",
        "items": {"type": "string", "enum": [value.value for value in values]},
        "description": description,
    }


_TOOL_SPECS: list[dict] = [
    {
        "name": "get_pantry",
        "description": (
            "List everything the user currently has at home, with quantities in "
            "grams and how close each item is to expiring. Call this before "
            "suggesting anything to cook, before answering 'what can I make', and "
            "before adding stock so you can tell topping up from correcting."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "add_pantry_items",
        "description": (
            "Add stock the user has bought, or correct a wrong quantity. Set "
            "replace=false to add to what is already there (they bought more "
            "rice) and replace=true to overwrite it (the stored amount was "
            "wrong). Only the user's wording tells you which. food_id must come "
            "from search_foods, get_pantry or a meal plan — never invent one."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "One entry per food being added or corrected.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "food_id": {"type": "string"},
                            "quantity_grams": {"type": "number", "exclusiveMinimum": 0},
                            "unit": {
                                "type": "string",
                                "description": "What the user counts in — 'kg', 'bunches'. Display only.",
                            },
                        },
                        "required": ["food_id", "quantity_grams", "unit"],
                        "additionalProperties": False,
                    },
                },
                "replace": {
                    "type": "boolean",
                    "description": "True overwrites the stored quantity; false adds to it.",
                },
            },
            "required": ["items", "replace"],
            "additionalProperties": False,
        },
    },
    {
        "name": "remove_pantry_item",
        "description": (
            "Take a food out of the user's stock entirely — they finished it or "
            "threw it out. To reduce a quantity rather than clear it, use "
            "add_pantry_items with replace=true instead."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"food_id": {"type": "string"}},
            "required": ["food_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_meal_plan",
        "description": (
            "Read the meal plan the user follows — every day, every meal, "
            "with portions and macros. Call this before answering anything about "
            "what they are eating this week."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "suggest_meal_plan",
        "description": (
            "Draw up a new meal plan using the app's own planner. It is not saved "
            "until the user agrees; saving replaces only the days it covers. "
            "Never write a plan yourself — the planner "
            "accounts for the user's metrics, past feedback and what is in the "
            "pantry, and a plan you invent would ignore all three."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "body_goal": {
                    "type": "string",
                    "enum": list(BodyGoal.__members__),
                    "description": "The user's goal. MAINTENANCE if they have not said.",
                },
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 7,
                    "description": "How many days, starting today. 7 for a whole week.",
                },
                "calorie_target": {
                    "type": ["number", "null"],
                    "description": (
                        "Daily kcal, only if the user named a figure (1200 to 5000). "
                        "Null to let the planner work it out."
                    ),
                },
                "allergies": _any_of(
                    FoodAllergy,
                    "Every allergy the user has mentioned in this conversation. Saved "
                    "ones are added automatically. Empty if none.",
                ),
                "dietary_restrictions": _any_of(
                    DietaryRestriction, "Every diet the user has said they follow. Empty if none."
                ),
                "medical_conditions": _any_of(
                    MedicalDietaryCondition,
                    "Every condition the user has said they have. Empty if none.",
                ),
                "source": {
                    "type": "string",
                    "enum": [source.value for source in PlanSource],
                    "description": (
                        "PANTRY to use only what is at home, which also says what to "
                        "buy to fill the gaps. LIBRARY otherwise."
                    ),
                },
            },
            "required": [
                "body_goal",
                "days",
                "calorie_target",
                "allergies",
                "dietary_restrictions",
                "medical_conditions",
                "source",
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "record_food_feedback",
        "description": (
            "Record that the user does not want a food suggested again. This is "
            "for an outright rejection only — editing a plan already teaches the "
            "planner, so do not call this when they simply swapped a meal."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "food_id": {"type": "string"},
                "signal": {
                    "type": "string",
                    "enum": [FeedbackSignal.DISLIKED],
                    "description": "The judgement being recorded.",
                },
            },
            "required": ["food_id", "signal"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_user_metrics",
        "description": (
            "Read the user's height, weight, activity level and calculated daily "
            "energy needs. Call this before explaining a calorie figure — never "
            "estimate one yourself."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_preparation_instructions",
        "description": (
            "Write step-by-step cooking instructions for a set of foods, as "
            "markdown. Use this whenever the user asks how to cook or prepare "
            "something. Pass the food names as they appear in the plan or pantry."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "foods": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                }
            },
            "required": ["foods"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_foods",
        "description": (
            "Find foods in the app's library by name, to get the food_id other "
            "tools need. Call this when the user names a food you have no "
            "food_id for, such as something they just bought. Look up everything "
            "they named in one call. Names are mostly English with some Swahili, "
            "so if one finds nothing, try the other language. is_plannable=false "
            "means a raw ingredient: what someone brings home from the shop is "
            "usually that, not the cooked dish."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 15,
                    "description": "One food name per entry, without quantities.",
                }
            },
            "required": ["queries"],
            "additionalProperties": False,
        },
    },
    {
        "name": "offer_food_swap",
        "description": (
            "Prepare to replace one dish in the saved meal plan with another, at "
            "the same calories. Nothing changes until the user agrees. Get food_id "
            "from get_meal_plan and new_food_id from search_foods, choosing one "
            "with is_plannable=true. If the user left the replacement to you, "
            "suggest one by name."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "day": {"type": "string", "enum": list(WEEK)},
                "meal": {"type": "string", "enum": list(plan_edits.MEALS)},
                "food_id": {"type": "string", "description": "The dish to take out."},
                "new_food_id": {"type": "string", "description": "The dish to put in."},
                "allergies": _any_of(
                    FoodAllergy,
                    "Every allergy the user has mentioned in this conversation. Saved "
                    "ones are added automatically. Empty if none.",
                ),
            },
            "required": ["day", "meal", "food_id", "new_food_id", "allergies"],
            "additionalProperties": False,
        },
    },
    {
        "name": "apply_pending_change",
        "description": (
            "Carry out the change that is waiting for the user's yes: saving a "
            "suggested plan, or a food swap. Call this only when their latest "
            "message agrees to it. The id is in the note about this user."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"change_id": {"type": "string"}},
            "required": ["change_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_shopping_list",
        "description": (
            "Work out what the user needs to buy to cook their saved meal plan, "
            "after using what is in the pantry. Call this for 'what should I buy' "
            "and 'what am I missing'. Never work the list out yourself."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 7,
                    "description": "How many days to shop for, starting today.",
                }
            },
            "required": ["days"],
            "additionalProperties": False,
        },
    },
    {
        "name": "save_dietary_needs",
        "description": (
            "Remember what the user cannot or does not eat, for every plan from "
            "now on. Call this when they say they have an allergy that is not "
            "saved yet. Only for the user, never for someone they cook for. It "
            "adds to what is saved and cannot remove anything."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "allergies": _any_of(FoodAllergy, "Allergies to add. Empty if none."),
                "dietary_restrictions": _any_of(
                    DietaryRestriction, "Diets to add, only if they asked. Empty if none."
                ),
                "medical_conditions": _any_of(
                    MedicalDietaryCondition, "Conditions to add, only if they asked. Empty if none."
                ),
            },
            "required": ["allergies", "dietary_restrictions", "medical_conditions"],
            "additionalProperties": False,
        },
    },
]

# Groq does not document a `strict` field on the function object, so it is off
# by default: an unknown field is as likely to be rejected as ignored, and a
# 400 on every chat request is a worse outcome than unenforced schemas. Turn it
# on once you have confirmed the model you run accepts it.
#
# The closed schema below is what actually does the work either way —
# `additionalProperties: false` plus a full `required` list is what stops a
# model inventing a field name, with or without the provider enforcing it.
STRICT_TOOLS = os.getenv("GROQ_STRICT_TOOLS", "").lower() in {"1", "true", "yes"}


def _wire(spec: dict) -> dict:
    """One tool in the provider's format.

    Groq speaks the OpenAI shape: a function object nested under a "type"
    discriminator, with the JSON Schema under "parameters". Keeping the specs
    separate means the descriptions — which move tool-calling accuracy more
    than the model choice does — are written once and survive the next
    provider.
    """
    function = {k: v for k, v in spec.items() if k != "strict"}
    if STRICT_TOOLS:
        function["strict"] = True
    return {"type": "function", "function": function}


TOOL_DEFINITIONS: list[dict] = [_wire(spec) for spec in _TOOL_SPECS]


def tool_names() -> list[str]:
    """Declared tool names, in their fixed order."""
    return [spec["name"] for spec in _TOOL_SPECS]


TOOL_DISPATCH: dict[str, ToolFn] = {
    "get_pantry": get_pantry,
    "add_pantry_items": add_pantry_items,
    "remove_pantry_item": remove_pantry_item,
    "get_meal_plan": get_meal_plan,
    "suggest_meal_plan": suggest_meal_plan,
    "record_food_feedback": record_food_feedback,
    "get_user_metrics": get_user_metrics,
    "get_preparation_instructions": get_preparation_instructions,
    "search_foods": search_foods,
    "offer_food_swap": offer_food_swap,
    "apply_pending_change": apply_pending_change,
    "get_shopping_list": get_shopping_list,
    "save_dietary_needs": save_dietary_needs,
}


# Paid tools, and whether calling one writes. The definitions above stay the same
# for every user — filtering them per tier would change the cached prefix — so a
# locked tool is refused at call time instead, with a message the model can
# relay. Pantry-mode planning gates itself inside the planner.
TOOL_FEATURES: dict[str, tuple[Feature, bool]] = {
    "get_pantry": (Feature.PANTRY, False),
    "add_pantry_items": (Feature.PANTRY, True),
    "remove_pantry_item": (Feature.PANTRY, True),
    "get_preparation_instructions": (Feature.PREPARATION_INSTRUCTIONS, True),
    "get_shopping_list": (Feature.SHOPPING_LIST, True),
}


def _locked(ctx: ToolContext, name: str) -> Optional[ToolOutcome]:
    """A refusal if this user's tier does not cover ``name``, else None."""
    gate = TOOL_FEATURES.get(name)
    if gate is None:
        return None

    feature, write = gate
    if is_admin(ctx.current_user.get("role")):
        return None

    access = access_for(ctx.db, ctx.current_user["user_id"], feature)
    if is_allowed(access, write):
        return None

    message = locked_message(feature, access)
    return ToolOutcome(
        result={"ok": False, "locked": True, "message": message},
        summary=message,
        ok=False,
        locked_feature=feature.value,
    )


async def run_tool(name: str, arguments: dict, ctx: ToolContext) -> ToolOutcome:
    """Execute one tool call, converting any failure into an answerable result.

    A raised exception here would end the turn with a 500 and lose the whole
    conversation. The model can recover from being told a tool failed; the user
    cannot recover from a blank screen.
    """
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        return ToolOutcome(
            result={"ok": False, "message": f"No such tool: {name}"},
            summary=f"Unknown tool {name}",
            ok=False,
        )

    try:
        refusal = _locked(ctx, name)
        if refusal is not None:
            return refusal

        outcome = fn(ctx, **arguments)
        return await outcome if inspect.isawaitable(outcome) else outcome
    except TypeError as exc:
        # Wrong arguments for the schema. Tell the model precisely what broke so
        # it can correct the call rather than repeat it.
        logger.warning("Tool %s called with bad arguments: %s", name, exc)
        return ToolOutcome(
            result={"ok": False, "message": f"Invalid arguments for {name}: {exc}"},
            summary=f"{name} was called incorrectly",
            ok=False,
        )
    except HTTPException as exc:
        # A controller refusing the request, in words meant to be read.
        if isinstance(exc.detail, dict):
            outcome = _refused(str(exc.detail.get("message") or "That did not work."))
            if exc.detail.get("code") == "feature_locked":
                outcome.result["locked"] = True
                outcome.locked_feature = exc.detail.get("feature")
            return outcome
        return _refused(str(exc.detail or "That did not work."))
    except Exception as exc:
        logger.exception("Tool %s failed", name)
        return ToolOutcome(
            result={"ok": False, "message": f"{name} failed: {exc}"},
            summary=f"{name} failed",
            ok=False,
        )
