"""Point each cooked food at the raw food you actually buy.

The catalogue stores what is on the plate. A shopping list needs what is in the
basket, and for anything that meets water or heat those are different weights —
often by a lot. Left alone the list says "buy 1.5 kg of rice" for what is really
500 g dry, and that is worse than an obvious error because it looks entirely
reasonable. Nobody double-checks a plausible number.

Each of these is a one-ingredient recipe: the same `food_ingredients` edge the
composite dishes use, with a single child and a ratio. That is deliberate. It
means the yield is authored once and every dish built on it inherits the figure
— pilau names cooked rice, cooked rice names dry rice — so correcting a ratio
corrects everything downstream instead of leaving thirty copies to drift.

`grams_per_reference` is raw grams per 100 g of the cooked food, every food in
the catalogue being quoted per 100 g.

Only where the number changes the answer. Cabbage and carrots lose almost
nothing on the heat, so an edge multiplying by about one would be a row nobody
can verify and nobody benefits from; those shop as themselves. The leafy greens
are the opposite case and are included: a leaf is mostly water.

Dry run by default:

    python scripts/backfill_yield_ratios.py
    python scripts/backfill_yield_ratios.py --apply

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
from models.food_ingredient_model import FoodIngredientModel  # noqa: E402
from models.food_model import FoodModel  # noqa: E402

# cooked food, raw food, raw grams per 100 g cooked, why
YIELDS = [
    # ── grains and pasta: the largest errors in the catalogue ─────────────────
    ("Ugali (Maize Meal)", "Maize Flour (Unga)", 28,
     "roughly one part unga to three of water"),
    ("Rice (White, Cooked)", "Rice (White, Raw)", 35,
     "dry rice takes up about two and a half times its weight"),
    ("Rice (Brown, Cooked)", "Rice (Brown, Raw)", 36, ""),
    ("Spaghetti (Cooked)", "Spaghetti (Dry)", 43, ""),

    # ── pulses: soaked and boiled, they roughly double and a half ─────────────
    ("Maharagwe (Red Beans)", "Red Beans (Dry)", 42, ""),
    ("Kidney Beans (Cooked)", "Kidney Beans (Dry)", 42, ""),
    ("Njahi (Black Beans)", "Njahi (Black Beans, Dry)", 42, ""),
    ("Ndengu (Green Grams/Mung Beans)", "Ndengu (Green Grams, Dry)", 40, ""),
    ("Cowpeas (Black-eyed Peas, Cooked)", "Cowpeas (Dry)", 42, ""),
    ("Lentils (Cooked)", "Lentils (Dry)", 40, ""),

    # ── leafy greens: mostly water, and they collapse ─────────────────────────
    ("Kale (Sukuma Wiki)", "Sukuma Wiki (Raw)", 180, "kale holds up better than most"),
    ("Spinach (Cooked)", "Spinach (Raw)", 250, ""),
    ("Managu (African Nightshade)", "Managu (Raw)", 250, ""),
    ("Mchicha (African Spinach)", "Mchicha (Raw)", 250, ""),
    ("Terere (Amaranth Leaves)", "Terere (Raw)", 250, ""),
    ("Kunde (Cowpea Leaves)", "Kunde (Raw)", 230, ""),

    # ── meat and fish: water lost to the pan ──────────────────────────────────
    ("Beef (Cooked)", "Beef (Raw)", 135, ""),
    ("Kuku (Chicken Grilled)", "Chicken (Raw)", 140, ""),
    ("Nyama Choma (Goat)", "Goat Meat (Raw)", 140, ""),
    ("Tilapia (Grilled)", "Tilapia (Raw)", 130, ""),
    ("Eggs (Boiled)", "Eggs", 113, "the shell is about a ninth of the weight"),

    # ── tubers: the peel, mostly ──────────────────────────────────────────────
    ("Potato (Boiled)", "Potatoes (Raw)", 115, ""),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the edges")
    args = parser.parse_args()

    db = sessionmaker(bind=create_engine(os.getenv("DATABASE_URL")))()

    try:
        by_name = {food.name: food for food in db.query(FoodModel).all()}

        missing, added, present = [], 0, 0

        for cooked_name, raw_name, grams, note in YIELDS:
            cooked = by_name.get(cooked_name)
            raw = by_name.get(raw_name)

            if cooked is None or raw is None:
                missing.append(cooked_name if cooked is None else raw_name)
                continue

            already = (
                db.query(FoodIngredientModel)
                .filter(
                    FoodIngredientModel.food_id == cooked.id,
                    FoodIngredientModel.ingredient_id == raw.id,
                )
                .first()
            )
            if already:
                present += 1
                continue

            multiple = grams / 100
            print(
                f"  {cooked_name:<34} <- {grams:>4} g {raw_name:<26} "
                f"({multiple:.2f}x){'  ' + note if note else ''}"
            )
            added += 1

            if args.apply:
                # Through the helper so the cycle and quantity checks apply to
                # the backfills exactly as they would to an endpoint.
                link_ingredient(db, cooked.id, raw.id, float(grams))

        if missing:
            print(f"\n  !! no such food: {', '.join(sorted(set(missing)))}")
            print("     run scripts/seed_base_ingredients.py --apply first")
            return 1

        if present:
            print(f"\n  {present} already linked, left alone")

        print(f"\n{'Linked' if args.apply else 'Would link'} {added} yields.")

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
