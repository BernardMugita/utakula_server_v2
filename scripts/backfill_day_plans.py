"""Populate the normalized day_plans tables from the legacy meal_plan JSON blob.

`_hydrate_meal_plan` builds its response from meal_plan_day -> meal_plan_meal ->
meal_plan_food_item. Plans created before those tables existed only have their
data in the `meal_plan` JSON column, so they hydrate as an empty week: the plan
row is found, the day_plans relationship returns nothing, and the user sees
nothing.

This reads each blob and writes the normalized rows, which is the migration the
blob was kept for. It reuses MealPlanController._populate_normalized_tables so
the rows are written exactly the way the application writes them — a
reimplementation here would be a second definition of the same shape, free to
drift.

Dry run by default:

    python scripts/backfill_day_plans.py
    python scripts/backfill_day_plans.py --apply

Idempotent: a plan that already has day rows is skipped, so it is safe to re-run
after a partial failure. Each plan commits separately, so one unusable blob
cannot roll back the rest.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from controllers.helpers.service_size_helper import ServingSizeHelper  # noqa: E402
from controllers.new_meal_plan_controller import MealPlanController  # noqa: E402
from models.food_model import FoodModel  # noqa: E402
from models.meal_plan_day_model import MealPlanDayModel  # noqa: E402
from models.meal_plan_model import MealPlanModel  # noqa: E402

controller = MealPlanController()

MEALS = ("breakfast", "lunch", "supper")


def as_list(blob):
    """The column is JSON; drivers return either a string or a decoded object."""
    if isinstance(blob, str):
        return json.loads(blob)
    return blob


def repair_item(item: dict, foods: dict) -> dict:
    """Fill in a portion weight where the blob has none.

    grams is NOT NULL on meal_plan_food_item. A handful of legacy items carry
    only a serving count, so the weight is recovered from the food's typical
    serving rather than writing a zero that would display as a 0 kcal portion.
    """
    grams = item.get("grams") or 0
    servings = item.get("servings") or 1.0

    if not grams:
        food = foods.get(item.get("id"))
        if food:
            grams = ServingSizeHelper.calculate_grams_from_servings(
                servings, food.macro_nutrient, str(getattr(food.meal_type, "value", food.meal_type))
            )

    return {**item, "grams": float(grams or 0), "servings": float(servings)}


def repair_blob(days: list, foods: dict) -> tuple:
    """Return (repaired days, item count, portions recovered)."""
    repaired = []
    items = recovered = 0

    for day in days:
        meals = {}
        for meal in MEALS:
            fixed_items = []
            for item in (day.get("meal_plan") or {}).get(meal) or []:
                items += 1
                fixed = repair_item(item, foods)
                if not item.get("grams") and fixed["grams"]:
                    recovered += 1
                fixed_items.append(fixed)
            meals[meal] = fixed_items
        repaired.append({**day, "meal_plan": meals})

    return repaired, items, recovered


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the rows")
    args = parser.parse_args()

    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1

    session = sessionmaker(bind=create_engine(url))()
    try:
        foods = {f.id: f for f in session.query(FoodModel).all()}
        normalized = {
            row[0] for row in session.query(MealPlanDayModel.meal_plan_id).distinct()
        }
        plans = session.query(MealPlanModel).all()

        pending = [p for p in plans if p.id not in normalized]
        print(f"{len(plans)} plans, {len(normalized)} already normalized, {len(pending)} to backfill")

        written = skipped = failed = 0
        repaired_portions = 0
        total_items = 0

        for plan in pending:
            try:
                days = as_list(plan.meal_plan)
                if not isinstance(days, list) or not days:
                    skipped += 1
                    continue

                repaired, items, recovered = repair_blob(days, foods)
                total_items += items
                repaired_portions += recovered

                if args.apply:
                    controller._populate_normalized_tables(session, plan.id, repaired)
                    session.commit()
                written += 1
            except Exception as exc:  # noqa: BLE001 - one bad blob must not stop the rest
                session.rollback()
                failed += 1
                print(f"   plan {plan.id[:8]} failed: {type(exc).__name__}: {exc}")

        print(f"\n  plans backfilled   : {written}")
        print(f"  food items         : {total_items}")
        print(f"  portions recovered : {repaired_portions}")
        print(f"  blobs unusable     : {skipped}")
        print(f"  failures           : {failed}")

        if not args.apply:
            print("\nDry run. Re-run with --apply to write.")

        return 1 if failed else 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
