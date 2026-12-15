"""Carry the food catalogue from one database to another.

The catalogue is three tables that only make sense together: `foods`, the
`calories` row each food has, and the `food_ingredients` edges that say what a
dish is made of. This script snapshots all three to `scripts/data/foods.json`
and replays that snapshot into whatever DATABASE_URL points at, so a new server
starts with the same foods the old one had.

Export from a database (defaults to `utakula` on the DATABASE_URL server):
    python scripts/seed_foods.py --export
    python scripts/seed_foods.py --export --source-db utakula_staging

Seed DATABASE_URL from the snapshot. Dry run by default:
    python scripts/seed_foods.py
    python scripts/seed_foods.py --apply

Foods keep their original ids, so meal plans, pantries and feedback copied
across from the old server still point at the right rows. Idempotent by name:
a food already present is left alone, whatever its id — which is also what
lets this run after seed_base_ingredients.py, whose ids are freshly made.
Ingredient edges are matched by name for the same reason.
"""

import argparse
import json
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

import os  # noqa: E402

from models.calorie_model import CalorieModel  # noqa: E402
from models.food_ingredient_model import FoodIngredientModel  # noqa: E402
from models.food_model import FoodModel, MealTypeEnum  # noqa: E402

SNAPSHOT = Path(__file__).resolve().parent / "data" / "foods.json"


def session_for(url):
    return sessionmaker(bind=create_engine(url))()


def export(source_db: str) -> int:
    url = make_url(os.getenv("DATABASE_URL")).set(database=source_db)
    db = session_for(url)

    try:
        foods = db.query(FoodModel).order_by(FoodModel.name).all()
        names = {food.id: food.name for food in foods}
        calories = {row.food_id: row for row in db.query(CalorieModel).all()}

        snapshot = {
            "foods": [
                {
                    "id": food.id,
                    "name": food.name,
                    "swahili_name": food.swahili_name,
                    "description": food.description,
                    "image_url": food.image_url,
                    "macro_nutrient": food.macro_nutrient,
                    "meal_type": food.meal_type.name,
                    "reference_portion_grams": food.reference_portion_grams,
                    "role": food.role,
                    "is_plannable": food.is_plannable,
                    "is_perishable": food.is_perishable,
                    "sealed_separately": food.sealed_separately,
                    "kit_price": None if food.kit_price is None else str(food.kit_price),
                    "allergens": food.allergens or [],
                    "dietary_tags": food.dietary_tags or [],
                    "suitable_for_conditions": food.suitable_for_conditions or [],
                    "calories": (
                        {
                            "total": calories[food.id].total,
                            "breakdown": calories[food.id].breakdown,
                        }
                        if food.id in calories
                        else None
                    ),
                }
                for food in foods
            ],
            # By name, so they resolve against whatever ids the target has.
            "ingredients": sorted(
                (
                    {
                        "food": names[edge.food_id],
                        "ingredient": names[edge.ingredient_id],
                        "grams_per_reference": edge.grams_per_reference,
                        "optional": edge.optional,
                    }
                    for edge in db.query(FoodIngredientModel).all()
                ),
                key=lambda edge: (edge["food"], edge["ingredient"]),
            ),
        }
    finally:
        db.close()

    missing = [food["name"] for food in snapshot["foods"] if food["calories"] is None]
    if missing:
        print(f"WARNING: no calories row for {missing}")

    SNAPSHOT.parent.mkdir(exist_ok=True)
    SNAPSHOT.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n")
    print(
        f"Exported {len(snapshot['foods'])} foods and "
        f"{len(snapshot['ingredients'])} ingredient edges from `{source_db}` "
        f"to {SNAPSHOT}."
    )
    return 0


def seed(apply: bool) -> int:
    if not SNAPSHOT.exists():
        print(f"ERROR: {SNAPSHOT} not found. Run with --export first.")
        return 1

    snapshot = json.loads(SNAPSHOT.read_text())
    db = session_for(os.getenv("DATABASE_URL"))

    try:
        by_name = {name: food_id for food_id, name in db.query(FoodModel.id, FoodModel.name)}
        taken_ids = set(by_name.values())

        added = 0
        for row in snapshot["foods"]:
            if row["name"] in by_name:
                continue

            # The original id unless something else already holds it.
            food_id = row["id"] if row["id"] not in taken_ids else str(uuid.uuid4())
            kcal = row["calories"]["total"] if row["calories"] else "-"
            print(f"  + {row['name']:<40} {kcal:>5} kcal  {row['meal_type'].lower()}")
            by_name[row["name"]] = food_id
            taken_ids.add(food_id)
            added += 1

            if not apply:
                continue

            db.add(
                FoodModel(
                    id=food_id,
                    name=row["name"],
                    swahili_name=row["swahili_name"],
                    description=row["description"],
                    image_url=row["image_url"],
                    macro_nutrient=row["macro_nutrient"],
                    meal_type=MealTypeEnum[row["meal_type"]],
                    reference_portion_grams=row["reference_portion_grams"],
                    role=row["role"],
                    is_plannable=row["is_plannable"],
                    is_perishable=row["is_perishable"],
                    sealed_separately=row["sealed_separately"],
                    kit_price=None if row["kit_price"] is None else Decimal(row["kit_price"]),
                    allergens=row["allergens"],
                    dietary_tags=row["dietary_tags"],
                    suitable_for_conditions=row["suitable_for_conditions"],
                )
            )
            if row["calories"]:
                db.add(
                    CalorieModel(
                        id=str(uuid.uuid4()),
                        food_id=food_id,
                        total=row["calories"]["total"],
                        breakdown=row["calories"]["breakdown"],
                    )
                )

        # Foods first, so every edge below has both ends to point at.
        if apply:
            db.flush()

        existing_edges = {
            (food_id, ingredient_id)
            for food_id, ingredient_id in db.query(
                FoodIngredientModel.food_id, FoodIngredientModel.ingredient_id
            )
        }
        edges = 0
        for edge in snapshot["ingredients"]:
            pair = (by_name[edge["food"]], by_name[edge["ingredient"]])
            if pair in existing_edges:
                continue
            print(f"  ~ {edge['food']} <- {edge['grams_per_reference']:g} g {edge['ingredient']}")
            existing_edges.add(pair)
            edges += 1

            if apply:
                db.add(
                    FoodIngredientModel(
                        id=str(uuid.uuid4()),
                        food_id=pair[0],
                        ingredient_id=pair[1],
                        grams_per_reference=edge["grams_per_reference"],
                        optional=edge["optional"],
                    )
                )

        skipped = len(snapshot["foods"]) - added
        if skipped:
            print(f"\n  {skipped} foods already present, left alone")
        print(
            f"\n{'Added' if apply else 'Would add'} {added} foods "
            f"and {edges} ingredient edges."
        )

        if apply:
            db.commit()
            print("Committed.")
        else:
            print("Dry run — pass --apply to write.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--export", action="store_true", help="write the snapshot from --source-db")
    parser.add_argument("--source-db", default="utakula", help="database to export from (default: utakula)")
    parser.add_argument("--apply", action="store_true", help="write the rows")
    args = parser.parse_args()

    if args.export:
        return export(args.source_db)
    return seed(args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
