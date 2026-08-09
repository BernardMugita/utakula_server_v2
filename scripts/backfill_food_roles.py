"""Populate foods.role.

Role is derived from meal_type and macro_nutrient when the column is null, so
the app works without this script. Running it matters for one reason: the
derivation cannot identify a vegetable. Nothing in the library is tagged Fiber,
and the leafy greens are tagged Protein — so Sukuma Wiki, Managu, Mchicha,
Terere, Kunde and Spinach all derive as proteins and compete for the protein
slot. A lunch of ugali and greens would satisfy the template while containing no
actual protein.

Writing the role explicitly fixes that and makes every classification visible
and editable rather than implied by a lookup table.

Dry run by default:

    python scripts/backfill_food_roles.py
    python scripts/backfill_food_roles.py --apply

The column is nullable, so this is reversible: setting a role back to NULL
restores the derived behaviour.
"""

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from controllers.helpers.food_roles import FoodRole, resolve_role  # noqa: E402
from models.food_model import FoodModel  # noqa: E402

# Leafy greens and salads that the macro_nutrient column misclassifies. Matched
# on name because that is the only signal the data actually carries.
VEGETABLE_NAMES = re.compile(
    r"sukuma|kunde|managu|terere|saga|mrenda|cabbage|spinach|kale|salad|"
    r"kachumbari|pumpkin leaf|amaranth|nightshade|broccoli|carrot|greens|mchicha",
    re.I,
)

# Deliberately not treated as vegetables: pulses are a legitimate protein source
# and should keep competing for the protein slot.
LEGUME_NAMES = re.compile(r"cowpea|black-?eyed|njahi|ndengu|green gram|lentil|bean", re.I)

# ...but the leaves of a pulse are a leafy green, not the pulse. Kunde is cowpea
# leaves; the legume rule would otherwise exclude it on the word "cowpea".
LEAF_NAMES = re.compile(r"leaves|leaf|\bkunde\b|\bmrenda\b|\bsaga\b", re.I)


def intended_role(food: FoodModel) -> FoodRole:
    if LEAF_NAMES.search(food.name):
        return FoodRole.VEGETABLE
    if VEGETABLE_NAMES.search(food.name) and not LEGUME_NAMES.search(food.name):
        return FoodRole.VEGETABLE
    return resolve_role(food)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args()

    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1

    session = sessionmaker(bind=create_engine(url))()
    try:
        foods = session.query(FoodModel).order_by(FoodModel.name).all()

        corrections, confirmations = [], []
        for food in foods:
            target = intended_role(food)
            if food.role == target.value:
                continue
            (corrections if target is not resolve_role(food) else confirmations).append(
                (food, target)
            )

        print(f"{len(foods)} foods\n")

        if corrections:
            print("Reclassified — the derived role was wrong:")
            for food, target in corrections:
                print(f"   {food.name[:44]:46} {resolve_role(food).value:10} -> {target.value}")

        print(f"\nConfirmed — writing the derived role explicitly: {len(confirmations)} foods")

        if not args.apply:
            print("\nDry run. Re-run with --apply to write.")
            return 0

        for food, target in corrections + confirmations:
            food.role = target.value
        session.commit()
        print(f"\nWrote roles for {len(corrections) + len(confirmations)} foods.")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
