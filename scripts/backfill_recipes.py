"""What the assembled dishes are made of.

The other half of the shopping problem. A list saying "buy 800 g of githeri" is
not a small error to be tightened up later — it is not a thing you can buy. You
buy maize and beans. Once the dishes expand, the list also stops repeating
itself: mandazi, mahamri and scones all resolve to flour, so one line says how
much flour the week needs instead of three lines naming pastries.

Quantities are grams of ingredient per 100 g of the finished dish, every food in
the catalogue being quoted per 100 g.

Where a dish contains something the catalogue already stores cooked, the recipe
names the cooked food rather than the raw one — pilau names cooked rice, which
names dry rice. The yield is then written down once, in I5, and every dish
inherits it. Correcting how much water rice takes up corrects pilau at the same
time, instead of leaving a second figure here to drift away from the first.

Optional ingredients — salt, oil, spices, yeast — are marked. They are not
dropped, because a kitchen does run out of oil; they are shown apart from the
shopping so the list does not tell anyone to go and buy three grams of salt.

Dry run by default:

    python scripts/backfill_recipes.py
    python scripts/backfill_recipes.py --apply

The report checks each recipe against the dish's stored calories. Cooking moves
water, not energy, so the ingredients of 100 g of a dish should carry roughly
the 100 g of dish's own calories. A large gap means either the quantities here
or the catalogue's figure is wrong, and it is worth knowing which.

Idempotent: an edge that already exists is left alone.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from controllers.helpers.food_ingredients import link_ingredient  # noqa: E402
from models.calorie_model import CalorieModel  # noqa: E402
from models.food_ingredient_model import FoodIngredientModel  # noqa: E402
from models.food_model import FoodModel  # noqa: E402

# A name ending in `?` is optional: assumed to be in the kitchen already, listed
# apart from the shopping rather than left out.
RECIPES = {
    # ── breakfast, fried and baked ────────────────────────────────────────────
    "Bhajia (Potato Fritters)": [
        ("Potatoes (Raw)", 78), ("Gram Flour (Besan)", 18),
        ("Cooking Oil?", 10), ("Chilli?", 2), ("Salt?", 1),
    ],
    "Blueberry Muffin": [
        ("Wheat Flour", 34), ("Sugar", 18), ("Butter", 14), ("Eggs", 14),
        ("Whole Milk", 12), ("Blueberries", 12), ("Baking Powder?", 1),
    ],
    "Cinnamon Roll": [
        ("Wheat Flour", 40), ("Sugar", 16), ("Butter", 12), ("Eggs", 8),
        ("Whole Milk", 14), ("Yeast?", 1), ("Cinnamon?", 1),
    ],
    # Reconciles at 1.5x and is left that way on purpose. A croissant is around
    # 400 kcal per 100 g in any reference table; the catalogue says 231, which
    # is closer to plain bread and does not describe a pastry that is a quarter
    # butter by weight. The quantities here are what you would buy, and the
    # shopping list is what this data is for — so the figure to correct is the
    # stored calorie, not the recipe.
    "Croissant": [
        ("Wheat Flour", 45), ("Butter", 22), ("Whole Milk", 14),
        ("Sugar", 4), ("Yeast?", 1),
    ],
    "Mahamri (Coconut Doughnut)": [
        ("Wheat Flour", 45), ("Coconut Milk", 18), ("Sugar", 12),
        ("Cooking Oil?", 10), ("Cardamom?", 1), ("Yeast?", 1),
    ],
    "Mandazi": [
        ("Wheat Flour", 48), ("Sugar", 12), ("Whole Milk", 14), ("Eggs", 8),
        ("Cooking Oil?", 10), ("Baking Powder?", 1),
    ],
    "Mkate Mayai (Egg Bread)": [
        ("Wheat Flour", 38), ("Eggs", 30), ("Onion", 8),
        ("Cooking Oil?", 10), ("Salt?", 1),
    ],
    "Mkate wa Kumimina (Coastal Bread)": [
        ("Rice (White, Raw)", 35), ("Coconut Milk", 30), ("Sugar", 12),
        ("Yeast?", 1),
    ],
    # Lean goat and tripe alone came to a third of the stated energy. Mutura is
    # stuffed with fat, not trimmed meat, and it is dense — more raw weight goes
    # in than comes out.
    "Mutura (Kenyan Sausage)": [
        ("Goat Meat (Raw)", 110), ("Tripe (Raw)", 15), ("Onion", 6),
        ("Cooking Oil?", 12), ("Chilli?", 2), ("Salt?", 1),
    ],
    "Samosa": [
        ("Beef (Raw)", 30), ("Wheat Flour", 26), ("Onion", 10),
        ("Cooking Oil?", 7), ("Chilli?", 2), ("Salt?", 1),
    ],
    "Scone": [
        ("Wheat Flour", 45), ("Whole Milk", 18), ("Butter", 15),
        ("Sugar", 10), ("Baking Powder?", 2),
    ],
    "Uji (Porridge)": [
        ("Millet Flour", 16), ("Whole Milk", 10), ("Sugar", 5),
    ],
    "Viazi Karai (Spiced Potato)": [
        ("Potatoes (Raw)", 75), ("Gram Flour (Besan)", 15),
        ("Cooking Oil?", 12), ("Chilli?", 2), ("Salt?", 1),
    ],

    # ── lunch and supper ──────────────────────────────────────────────────────
    # Deep frying is most of the energy here: chips carry the oil they were
    # cooked in, and at 14 g the sums came out at well under two thirds.
    "Chips Mayai (French Fries Omelette)": [
        ("Potatoes (Raw)", 85), ("Eggs", 28), ("Cooking Oil?", 22), ("Salt?", 1),
    ],
    "Githeri (Maize & Beans)": [
        ("Maize (Dry)", 22), ("Red Beans (Dry)", 16), ("Onion", 6),
        ("Cooking Oil?", 2), ("Salt?", 1),
    ],
    "Irio (Mashed Potatoes with Peas and Corn)": [
        ("Potatoes (Raw)", 80), ("Green Maize (Fresh)", 30),
        ("Green Peas (Fresh)", 25), ("Salt?", 1),
    ],
    "Matumbo (Tripe Stew)": [
        ("Tripe (Raw)", 70), ("Tomato", 15), ("Onion", 10),
        ("Cooking Oil?", 3), ("Salt?", 1),
    ],
    "Mukimo": [
        ("Potatoes (Raw)", 60), ("Green Maize (Fresh)", 25),
        ("Mchicha (Raw)", 25), ("Red Beans (Dry)", 12), ("Salt?", 1),
    ],
    # Names the cooked rice, not the dry: the yield lives in one place.
    "Pilau (Spiced Rice)": [
        ("Rice (White, Cooked)", 62), ("Beef (Raw)", 18), ("Onion", 8),
        ("Cooking Oil?", 3), ("Pilau Masala?", 1),
    ],
    "Samaki (Fish with Coconut)": [
        ("Tilapia (Raw)", 65), ("Coconut Milk", 32), ("Tomato", 10),
        ("Onion", 8), ("Cooking Oil?", 4),
    ],

    # ── the side ──────────────────────────────────────────────────────────────
    "Kachumbari (Tomato Onion Salad)": [
        ("Tomato", 55), ("Onion", 30), ("Lemon", 6), ("Coriander (Dhania)", 5),
        ("Chilli?", 4), ("Salt?", 1),
    ],

    # ── drinks ────────────────────────────────────────────────────────────────
    "Chai (Kenyan Spiced Tea with Milk)": [
        ("Whole Milk", 45), ("Sugar", 8), ("Tea Leaves?", 1),
        ("Ginger?", 1), ("Cardamom?", 1),
    ],
    "Tea with Milk": [
        ("Whole Milk", 12), ("Sugar", 1), ("Tea Leaves?", 1),
    ],
    "Mango Juice": [("Mango", 90)],
    "Orange Juice": [("Orange", 96)],
    "Mursik (Fermented Milk)": [("Whole Milk", 100)],
}


def parse(entry):
    """`Salt?` means optional."""
    name, grams = entry
    return (name[:-1], grams, True) if name.endswith("?") else (name, grams, False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the edges")
    args = parser.parse_args()

    db = sessionmaker(bind=create_engine(os.getenv("DATABASE_URL")))()

    try:
        foods = {food.name: food for food in db.query(FoodModel).all()}
        kcal = {
            row.food_id: row.total for row in db.query(CalorieModel).all()
        }

        missing, added, present, warnings = set(), 0, 0, []

        for dish_name, entries in RECIPES.items():
            dish = foods.get(dish_name)
            if dish is None:
                missing.add(dish_name)
                continue

            print(f"\n{dish_name}")
            energy = 0.0

            for entry in entries:
                name, grams, optional = parse(entry)
                ingredient = foods.get(name)

                if ingredient is None:
                    missing.add(name)
                    continue

                energy += grams * kcal.get(ingredient.id, 0) / 100

                already = (
                    db.query(FoodIngredientModel)
                    .filter(
                        FoodIngredientModel.food_id == dish.id,
                        FoodIngredientModel.ingredient_id == ingredient.id,
                    )
                    .first()
                )
                if already:
                    present += 1
                    continue

                print(f"    {grams:>5} g  {name}{'  (optional)' if optional else ''}")
                added += 1

                if args.apply:
                    link_ingredient(db, dish.id, ingredient.id, float(grams), optional)

            stated = kcal.get(dish.id, 0)
            if stated:
                ratio = energy / stated
                flag = "" if 0.75 <= ratio <= 1.30 else "   <-- check"
                print(f"    {'':>5}    ingredients {energy:.0f} kcal vs stated {stated} kcal"
                      f"  ({ratio:.2f}x){flag}")
                if flag:
                    warnings.append((dish_name, round(energy), stated, round(ratio, 2)))

        if missing:
            print(f"\n  !! no such food: {', '.join(sorted(missing))}")
            print("     run scripts/seed_base_ingredients.py --apply first")
            return 1

        if present:
            print(f"\n  {present} edges already present, left alone")

        if warnings:
            print("\n  Calories are conserved by cooking, so these are worth a look:")
            for name, got, stated, ratio in warnings:
                print(f"    {name:<40} {got:>5} vs {stated:>5} kcal  ({ratio}x)")

        print(f"\n{'Linked' if args.apply else 'Would link'} {added} ingredients "
              f"across {len(RECIPES)} dishes.")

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
