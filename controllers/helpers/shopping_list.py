"""What to buy to cook a planned week, given what is at home.

Every serving is drawn from one ledger, so a bag of rice covers one supper and
not five. What stock cannot cover is broken down into the dish's ingredients,
because people buy flour and beans and not cooked githeri; a dish with no
recipe is listed as itself.
"""

from collections import defaultdict
from types import SimpleNamespace

from sqlalchemy.orm import Session, selectinload

from controllers.helpers.pantry_ledger import MAX_SUPPLY_DEPTH, PantryLedger, Recipes
from controllers.helpers.pantry_scope import pantry_scope
from models.food_model import FoodModel
from models.pantry_item_model import PantryItemModel

# Less than this is a rounding remainder and not a reason to go to the shop.
WORTH_BUYING_GRAMS = 1.0


def _servings(days: list[dict]):
    """(food id, grams) for everything served; everyone's share in a family plan."""
    for day in days:
        for dishes in day["meal_plan"].values():
            for dish in dishes or []:
                shares = dish.get("member_portions")
                if not shares:
                    yield dish["id"], dish["grams"]
                    continue
                for share in shares:
                    instead = share.get("swap")
                    if instead:
                        yield instead["food_id"], instead["grams"]
                    else:
                        yield dish["id"], share["grams"]


def shopping_list(db: Session, user_id: str, days: list[dict]) -> list[dict]:
    foods = {
        food.id: food
        for food in db.query(FoodModel).options(selectinload(FoodModel.ingredients)).all()
    }
    recipes = Recipes.from_foods(
        SimpleNamespace(
            food_id=food.id, ingredients=food.ingredients,
            reference_portion_grams=food.reference_portion_grams,
        )
        for food in foods.values()
    )
    stock = db.query(PantryItemModel).filter(
        PantryItemModel.user_id == pantry_scope(db, user_id).holder_id
    ).all()
    ledger = PantryLedger.from_items(stock, recipes=recipes)

    to_buy: dict[str, float] = defaultdict(float)

    def need(food_id: str, grams: float, depth: int = 0) -> None:
        missing = grams - ledger.take(food_id, grams)
        if missing <= 0:
            return
        parts = [part for part in recipes.of(food_id) if part[1] > 0]
        if not parts or depth >= MAX_SUPPLY_DEPTH:
            to_buy[food_id] += missing
            return
        for ingredient, per_gram, _optional in parts:
            need(ingredient, missing * per_gram, depth + 1)

    for food_id, grams in _servings(days):
        need(food_id, grams)

    return sorted(
        (
            {"food_id": food_id, "food_name": foods[food_id].name, "grams": round(grams)}
            for food_id, grams in to_buy.items()
            if grams >= WORTH_BUYING_GRAMS and food_id in foods
        ),
        key=lambda line: line["food_name"],
    )
