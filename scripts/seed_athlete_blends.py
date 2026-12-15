"""Add the five Athlete-0 pre and post workout blends to the food graph.

Each blend is a `foods` row with `is_plannable = False` and `role = 'blend'`,
composed of base ingredient edges hanging off `food_ingredients`.

The five blends:
  - Mwendo (Pre / Endurance)
  - Nguvu (Post / Muscle Gain)
  - Mizani (Post / Weight Loss)
  - Safari (Post / Endurance - Maintenance)
  - Kiini (Pre & Post / Strength, Team Sport, General - Core/Maintenance)

Dry run by default:
    python scripts/seed_athlete_blends.py
    python scripts/seed_athlete_blends.py --apply

Idempotent: if a blend already exists by name, it is skipped.
"""

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

import os  # noqa: E402

from controllers.helpers.blend_nutrition import (  # noqa: E402
    allergen_union,
    dominant_macro,
    total_nutrition,
)
from controllers.helpers.blend_substitutions import SWAPS  # noqa: E402
from models.calorie_model import CalorieModel  # noqa: E402
from models.food_ingredient_model import FoodIngredientModel  # noqa: E402
from models.food_model import FoodModel, MealTypeEnum  # noqa: E402

# The 5 Athlete-0 Blends authored for a 70kg reference athlete
BLENDS = [
    {
        "name": "Mwendo",
        "swahili_translation": "pace",
        "description": "Pre-workout blend for endurance. High carb, fat-free, low fiber for rapid gastric emptying.",
        "image_url": "mwendo-blend.png",
        "suitable_for_conditions": ["hypertension"],
        "ingredients": [
            ("Banana", 120.0, False),
            ("Rolled Oats", 30.0, False),
            ("Honey", 25.0, False),
            ("Skim Milk", 200.0, False),
            ("Coconut Water", 100.0, False),
            ("Salt", 0.5, True),
        ],
    },
    {
        "name": "Nguvu",
        "swahili_translation": "strength",
        "description": "Post-workout recovery blend for muscle gain. High protein (30g) and slow/fast amino acid release.",
        "image_url": "nguvu-blend.png",
        "suitable_for_conditions": [],
        "ingredients": [
            ("Rolled Oats", 40.0, False),
            ("Banana", 100.0, False),
            ("Groundnuts (Roasted)", 20.0, False),
            ("Honey", 15.0, False),
            ("Whole Milk", 250.0, False),
            ("Skim Milk Powder", 25.0, False),
        ],
    },
    {
        "name": "Mizani",
        "swahili_translation": "the scale",
        "description": "Post-workout blend for weight loss. Keeps protein near 0.3g/kg in caloric deficit with high fiber for satiety.",
        "image_url": "mizani-blend.png",
        "suitable_for_conditions": [],
        "ingredients": [
            ("Skim Milk", 250.0, False),
            ("Skim Milk Powder", 25.0, False),
            ("Banana", 80.0, False),
            ("Rolled Oats", 20.0, False),
            ("Chia Seeds", 10.0, False),
            ("Cinnamon", 0.5, True),
        ],
    },
    {
        "name": "Safari",
        "swahili_translation": "the journey",
        "description": "Post-workout refuel blend for long endurance sessions. High glycogen resynthesis carbohydrate payload.",
        "image_url": "safari-blend.png",
        "suitable_for_conditions": [],
        "ingredients": [
            ("Sweet Potato (Boiled)", 150.0, False),
            ("Banana", 120.0, False),
            ("Dried Dates", 30.0, False),
            ("Whole Milk", 250.0, False),
            ("Skim Milk Powder", 30.0, False),
            ("Salt", 0.75, True),
            ("Ginger", 3.0, True),
        ],
    },
    {
        "name": "Kiini",
        "swahili_translation": "the core",
        "description": "Everyday pre/post-workout core blend for maintenance and general athletic activity.",
        "image_url": "kiini-blend.png",
        "suitable_for_conditions": [],
        "ingredients": [
            ("Rolled Oats", 35.0, False),
            ("Banana", 100.0, False),
            ("Groundnuts (Roasted)", 15.0, False),
            ("Honey", 10.0, False),
            ("Whole Milk", 200.0, False),
            ("Skim Milk Powder", 15.0, False),
        ],
    },
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the rows")
    args = parser.parse_args()

    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        print("DATABASE_URL not set in environment or .env file.")
        return 1

    engine = create_engine(db_url)
    db = sessionmaker(bind=engine)()

    try:
        # Load existing foods map by name
        food_map = {food.name: food for food in db.query(FoodModel).all()}

        # Allergen tags the swap engine depends on. Without these an allergic
        # athlete is served the thing they are allergic to, so they are asserted
        # here rather than assumed to have been set at ingredient seed time.
        KNOWN_ALLERGENS = {
            "Skim Milk": ["dairy"],
            "Skim Milk Powder": ["dairy"],
            "Whole Milk": ["dairy"],
            "Coconut Milk": [],
            "Groundnuts (Roasted)": ["peanuts"],
        }

        for ing_name, default_allergens in KNOWN_ALLERGENS.items():
            food = food_map.get(ing_name)
            if not food:
                continue
            current = set(food.allergens or [])
            updated = current | set(default_allergens)
            if updated != current:
                food.allergens = sorted(updated)
                print(f"  ! {ing_name:<22} allergens -> {food.allergens}")

        # Verify every food this script needs is present — including the swap
        # targets, since a blend that cannot be made dairy-free is not usable.
        required = {
            ing_name for blend in BLENDS for ing_name, _, _ in blend["ingredients"]
        } | {
            candidate
            for groups in SWAPS.values()
            for group in groups
            for candidate, _ in group
        }

        missing_base = sorted(required - set(food_map))
        if missing_base:
            print(f"ERROR: Missing base ingredients in database: {missing_base}")
            print("Please run `python scripts/seed_base_ingredients.py --apply` first.")
            return 1

        print(f"All base ingredients present. Processing {len(BLENDS)} Athlete-0 blends...\n")

        for blend_spec in BLENDS:
            name = blend_spec["name"]
            items = [
                (food_map[ing_name], grams)
                for ing_name, grams, _ in blend_spec["ingredients"]
            ]
            kcal, breakdown = total_nutrition(items)
            portion = int(round(sum(grams for _, grams, _ in blend_spec["ingredients"])))
            allergens = allergen_union(food for food, _ in items)

            existing = food_map.get(name)
            if existing is not None:
                # Already seeded. The recipe is left alone — editing it would
                # rewrite the nutrition behind logs that already reference it —
                # but the copy is refreshed, since it lives on columns that did
                # not exist when the first seed ran.
                changes = []
                if existing.swahili_name != blend_spec["swahili_translation"]:
                    existing.swahili_name = blend_spec["swahili_translation"]
                    changes.append("swahili_name")
                if existing.description != blend_spec["description"]:
                    existing.description = blend_spec["description"]
                    changes.append("description")

                note = f"updated {', '.join(changes)}" if changes else "up to date"
                print(f"  = {name:<10} (exists, {note})")
                continue

            print(
                f"  + {name:<10} portion={portion}g  kcal={kcal:>6.0f}  "
                f"C:{breakdown['carbohydrate']['amount']}g "
                f"P:{breakdown['protein']['amount']}g "
                f"F:{breakdown['fat']['amount']}g  allergens={allergens}"
            )

            if not args.apply:
                continue

            blend_food = FoodModel(
                id=str(uuid.uuid4()),
                name=name,
                swahili_name=blend_spec["swahili_translation"],
                description=blend_spec["description"],
                image_url=blend_spec["image_url"],
                macro_nutrient=dominant_macro(breakdown),
                meal_type=MealTypeEnum.BEVERAGE,
                reference_portion_grams=portion,
                role="blend",
                is_plannable=False,
                allergens=allergens,
                dietary_tags=["vegetarian"],
                suitable_for_conditions=blend_spec["suitable_for_conditions"],
            )
            db.add(blend_food)
            db.flush()

            db.add(
                CalorieModel(
                    id=str(uuid.uuid4()),
                    food_id=blend_food.id,
                    total=int(round(kcal)),
                    breakdown=breakdown,
                )
            )

            for (ing_name, grams, optional) in blend_spec["ingredients"]:
                db.add(
                    FoodIngredientModel(
                        id=str(uuid.uuid4()),
                        food_id=blend_food.id,
                        ingredient_id=food_map[ing_name].id,
                        grams_per_reference=grams,
                        optional=optional,
                    )
                )

        if args.apply:
            db.commit()
            print("\nSuccessfully seeded Athlete-0 blends and ingredient edges.")
        else:
            print("\nDry run complete — pass --apply to write to database.")

        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
