"""Add the base ingredients that dishes are made of.

A base ingredient is a food nothing else expands into: flour, dry rice, an
onion. It is a `foods` row like any other, so it can sit in a pantry and be
bought, but it carries `is_plannable = False` — nobody should be offered 300 g
of wheat flour as a staple.

These exist so I5 and I6 have something to point at. Two jobs:

  * a raw counterpart for the foods stored cooked, where cooking changes the
    weight enough to matter — rice, ugali, pulses, pasta. Those are the silent
    errors: a list saying "buy 1.5 kg of rice" for what is really 500 g dry
    looks perfectly reasonable.
  * the components of the assembled dishes — flour, oil, onions, spices.

Foods whose raw and cooked weights are near enough the same (cabbage, carrots,
the leafy greens) deliberately get no counterpart here. An edge that multiplies
by roughly one is a row nobody can check and nobody benefits from; those foods
shop as themselves.

Nutrition is per 100 g, from ordinary reference tables. Where a thing is not
eaten in nutritionally meaningful quantity — salt, yeast, baking powder, the
spices — the figures are recorded as zero rather than guessed at. Nothing here
is plannable, so no calculation depends on them; the rows exist because the
column is NOT NULL and because a later decision to plan one should not be
blocked on data entry.

Dry run by default:

    python scripts/seed_base_ingredients.py
    python scripts/seed_base_ingredients.py --apply

Idempotent: a name that already exists is left alone, so re-running adds only
what is missing.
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

from models.calorie_model import CalorieModel  # noqa: E402
from models.food_model import FoodModel, MealTypeEnum  # noqa: E402

# Energy per gram, used to split the total across the breakdown the same way the
# existing rows do.
PER_GRAM = {"carbohydrate": 4.0, "protein": 4.0, "fat": 9.0, "fiber": 2.0}

# name, image, macro, role, meal_type, kcal, carbs, protein, fat, fibre
#
# `role` groups the shopping list the way a market is walked. The condiments and
# spices are left without one on purpose: there is no role in the enum that
# describes them, and inventing one would ripple into the planner for foods the
# planner never sees. They fall to the list's "Everything else" heading, which
# is where a bottle of oil belongs anyway.
INGREDIENTS = [
    # ── flours, grains and pasta ───────────────────────────────────────────────
    ("Maize Flour (Unga)", "maize-flour.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 361, 76.9, 6.9, 3.9, 7.3),
    ("Millet Flour", "millet-flour.png", "Carbohydrate", "staple", "BREAKFAST", 378, 73.0, 11.0, 4.2, 8.5),
    ("Wheat Flour", "wheat-flour.png", "Carbohydrate", "staple", "BREAKFAST", 364, 76.3, 10.3, 1.0, 2.7),
    ("Gram Flour (Besan)", "gram-flour.png", "Carbohydrate", "staple", "BREAKFAST", 387, 57.8, 22.4, 6.7, 10.8),
    ("Rice (White, Raw)", "rice-raw.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 365, 80.0, 7.1, 0.7, 1.3),
    ("Rice (Brown, Raw)", "brown-rice-raw.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 370, 77.2, 7.9, 2.9, 3.5),
    ("Spaghetti (Dry)", "spaghetti-dry.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 371, 74.7, 13.0, 1.5, 3.2),
    ("Maize (Dry)", "dry-maize.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 365, 74.0, 9.4, 4.7, 7.3),

    # ── pulses, dry ───────────────────────────────────────────────────────────
    ("Red Beans (Dry)", "red-beans-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 333, 60.0, 23.6, 0.8, 24.9),
    ("Kidney Beans (Dry)", "kidney-beans-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 333, 60.0, 23.6, 0.8, 24.9),
    ("Njahi (Black Beans, Dry)", "njahi-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 341, 62.4, 21.6, 1.4, 15.5),
    ("Ndengu (Green Grams, Dry)", "ndengu-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 347, 62.6, 23.9, 1.2, 16.3),
    ("Cowpeas (Dry)", "cowpeas-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 336, 60.0, 23.5, 1.3, 10.6),
    ("Lentils (Dry)", "lentils-dry.png", "Protein", "protein", "SUPPER_OR_LUNCH", 352, 63.4, 24.6, 1.1, 10.7),

    # ── produce ───────────────────────────────────────────────────────────────
    ("Potatoes (Raw)", "potatoes-raw.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 77, 17.5, 2.0, 0.1, 2.2),
    ("Onion", "onion.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 40, 9.3, 1.1, 0.1, 1.7),
    ("Tomato", "tomato.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 18, 3.9, 0.9, 0.2, 1.2),
    ("Green Peas (Fresh)", "green-peas.png", "Protein", "vegetable", "SUPPER_OR_LUNCH", 81, 14.5, 5.4, 0.4, 5.7),
    ("Green Maize (Fresh)", "green-maize.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 86, 19.0, 3.3, 1.4, 2.0),
    ("Chilli", "chilli.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 40, 8.8, 1.9, 0.4, 1.5),
    ("Lemon", "lemon.png", "Carbohydrate", "fruit", "FRUIT", 29, 9.3, 1.1, 0.3, 2.8),
    # For the muffin. A blueberry muffin whose recipe omits blueberries would
    # send you to the shop for everything except the thing it is named after.
    ("Blueberries", "blueberries.png", "Carbohydrate", "fruit", "FRUIT", 57, 14.5, 0.7, 0.3, 2.4),
    ("Coriander (Dhania)", "dhania.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 23, 3.7, 2.1, 0.5, 2.8),
    ("Ginger", "ginger.png", "Carbohydrate", None, "SUPPER_OR_LUNCH", 80, 17.8, 1.8, 0.8, 2.0),

    # ── leafy greens, raw ─────────────────────────────────────────────────────
    #
    # These earn counterparts where cabbage and carrots do not. A leaf is mostly
    # water and collapses on the heat: 100 g of cooked sukuma started as nearly
    # 200 g in the basket, and a plate of managu or mchicha closer to 250 g. That
    # is the rice-sized error, not the rounding-sized one — without these the
    # list sends you home with a third of the greens the week needs.
    ("Sukuma Wiki (Raw)", "sukuma-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 49, 8.8, 4.3, 0.9, 3.6),
    ("Spinach (Raw)", "spinach-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 23, 3.6, 2.9, 0.4, 2.2),
    ("Managu (Raw)", "managu-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 40, 6.0, 4.6, 0.6, 2.5),
    ("Mchicha (Raw)", "mchicha-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 23, 4.0, 2.5, 0.3, 2.2),
    ("Terere (Raw)", "terere-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 23, 4.0, 2.5, 0.3, 2.2),
    ("Kunde (Raw)", "kunde-raw.png", "Carbohydrate", "vegetable", "SUPPER_OR_LUNCH", 44, 8.0, 4.7, 0.3, 3.0),

    # ── animal and dairy ──────────────────────────────────────────────────────
    ("Eggs", "eggs.png", "Protein", "protein", "BREAKFAST", 143, 0.7, 12.6, 9.5, 0.0),
    ("Beef (Raw)", "beef-raw.png", "Protein", "protein", "SUPPER_OR_LUNCH", 250, 0.0, 26.0, 15.0, 0.0),
    ("Goat Meat (Raw)", "goat-raw.png", "Protein", "protein", "SUPPER_OR_LUNCH", 109, 0.0, 20.6, 2.3, 0.0),
    ("Chicken (Raw)", "chicken-raw.png", "Protein", "protein", "SUPPER_OR_LUNCH", 143, 0.0, 21.4, 6.2, 0.0),
    ("Tilapia (Raw)", "tilapia-raw.png", "Protein", "protein", "SUPPER_OR_LUNCH", 96, 0.0, 20.1, 1.7, 0.0),
    ("Tripe (Raw)", "tripe-raw.png", "Protein", "protein", "SUPPER_OR_LUNCH", 85, 0.0, 12.1, 3.7, 0.0),
    ("Butter", "butter.png", "Fat", None, "BREAKFAST", 717, 0.1, 0.9, 81.1, 0.0),
    ("Coconut Milk", "coconut-milk.png", "Fat", None, "SUPPER_OR_LUNCH", 230, 5.5, 2.3, 23.8, 2.2),

    # ── the cupboard ──────────────────────────────────────────────────────────
    ("Cooking Oil", "cooking-oil.png", "Fat", None, "SUPPER_OR_LUNCH", 884, 0.0, 0.0, 100.0, 0.0),
    ("Sugar", "sugar.png", "Carbohydrate", None, "BREAKFAST", 387, 100.0, 0.0, 0.0, 0.0),
    ("Salt", "salt.png", "Carbohydrate", None, "SUPPER_OR_LUNCH", 0, 0.0, 0.0, 0.0, 0.0),
    ("Tea Leaves", "tea-leaves.png", "Carbohydrate", "beverage", "BEVERAGE", 0, 0.0, 0.0, 0.0, 0.0),
    ("Yeast", "yeast.png", "Protein", None, "BREAKFAST", 0, 0.0, 0.0, 0.0, 0.0),
    ("Baking Powder", "baking-powder.png", "Carbohydrate", None, "BREAKFAST", 0, 0.0, 0.0, 0.0, 0.0),
    ("Cardamom", "cardamom.png", "Carbohydrate", None, "BEVERAGE", 0, 0.0, 0.0, 0.0, 0.0),
    ("Cinnamon", "cinnamon.png", "Carbohydrate", None, "BREAKFAST", 0, 0.0, 0.0, 0.0, 0.0),
    ("Pilau Masala", "pilau-masala.png", "Carbohydrate", None, "SUPPER_OR_LUNCH", 0, 0.0, 0.0, 0.0, 0.0),

    # ── Athlete-0 base ingredients ───────────────────────────────────────────
    ("Rolled Oats", "rolled-oats.png", "Carbohydrate", "staple", "BREAKFAST", 389, 66.3, 16.9, 6.9, 10.6),
    ("Skim Milk Powder", "skim-milk-powder.png", "Protein", "protein", "BEVERAGE", 362, 51.6, 36.2, 0.8, 0.0),
    ("Skim Milk", "skim-milk.png", "Protein", "beverage", "BEVERAGE", 42, 5.0, 3.5, 0.2, 0.0),
    ("Whole Milk", "whole-milk.png", "Fat", "beverage", "BEVERAGE", 61, 4.7, 3.2, 3.3, 0.0),
    ("Coconut Water", "coconut-water.png", "Carbohydrate", "beverage", "BEVERAGE", 19, 3.7, 0.7, 0.2, 1.1),
    ("Groundnuts (Roasted)", "groundnuts-roasted.png", "Protein", "protein", "BREAKFAST", 585, 16.1, 25.8, 49.2, 8.5),
    ("Chia Seeds", "chia-seeds.png", "Fat", None, "BREAKFAST", 486, 42.1, 16.5, 30.7, 34.4),
    ("Dried Dates", "dried-dates.png", "Carbohydrate", "fruit", "FRUIT", 282, 75.0, 2.5, 0.4, 8.0),
    ("Sweet Potato (Boiled)", "sweet-potato-boiled.png", "Carbohydrate", "staple", "SUPPER_OR_LUNCH", 76, 17.7, 1.4, 0.1, 2.5),
    ("Honey", "honey.png", "Carbohydrate", None, "BREAKFAST", 304, 82.4, 0.3, 0.0, 0.2),
]


def breakdown_for(carbs, protein, fat, fibre) -> dict:
    """Split the macros out the way the existing rows store them."""
    amounts = {"carbohydrate": carbs, "protein": protein, "fat": fat, "fiber": fibre}
    return {
        nutrient: {
            "amount": amount,
            "calories": round(amount * PER_GRAM[nutrient]),
            "unit": "g",
        }
        for nutrient, amount in amounts.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the rows")
    args = parser.parse_args()

    engine = create_engine(os.getenv("DATABASE_URL"))
    db = sessionmaker(bind=engine)()

    try:
        existing = {name for (name,) in db.query(FoodModel.name).all()}

        to_add = [row for row in INGREDIENTS if row[0] not in existing]
        skipped = [row[0] for row in INGREDIENTS if row[0] in existing]

        for name, image, macro, role, meal_type, kcal, carbs, protein, fat, fibre in to_add:
            print(f"  + {name:<28} {kcal:>4} kcal  role={role or '-'}")

            if not args.apply:
                continue

            food = FoodModel(
                id=str(uuid.uuid4()),
                name=name,
                image_url=image,
                macro_nutrient=macro,
                meal_type=MealTypeEnum[meal_type],
                reference_portion_grams=100,
                role=role,
                is_plannable=False,
                allergens=[],
                dietary_tags=[],
                suitable_for_conditions=[],
            )
            db.add(food)
            db.flush()

            db.add(
                CalorieModel(
                    id=str(uuid.uuid4()),
                    food_id=food.id,
                    total=kcal,
                    breakdown=breakdown_for(carbs, protein, fat, fibre),
                )
            )

        if skipped:
            print(f"\n  {len(skipped)} already present, left alone")

        print(f"\n{'Added' if args.apply else 'Would add'} {len(to_add)} ingredients.")

        if args.apply:
            db.commit()
            print("Committed.")
        else:
            print("Dry run — pass --apply to write.")

        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
