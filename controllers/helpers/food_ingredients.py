"""Writing and walking the composition graph.

Expansion recurses — a dish may name a cooked intermediate, which names a raw
good — so the graph has to be a DAG. A cycle is not a wrong number here; it is
a request that never returns. The database refuses a food made directly of
itself; anything longer needs to see the graph, which is what this module is
for.
"""

from typing import Iterable, List, Optional, Set

from sqlalchemy.orm import Session

from models.food_ingredient_model import FoodIngredientModel

# How deep a chain may run. Real food does not nest anything like this far —
# dish to intermediate to raw good is three — so hitting it means the data is
# wrong rather than elaborate, and stopping is better than looping.
MAX_EXPANSION_DEPTH = 6


class IngredientCycleError(ValueError):
    """Adding this edge would let a food contain itself."""


def ingredients_of(db: Session, food_id) -> List[FoodIngredientModel]:
    return (
        db.query(FoodIngredientModel)
        .filter(FoodIngredientModel.food_id == str(food_id))
        .all()
    )


def reachable_from(db: Session, food_id, _seen: Optional[Set[str]] = None) -> Set[str]:
    """Every food reachable by following edges down from `food_id`.

    Depth-first with a visited set, so a graph that is already broken is
    surveyed rather than recursed into forever.
    """
    seen: Set[str] = set() if _seen is None else _seen

    for edge in ingredients_of(db, food_id):
        child = str(edge.ingredient_id)
        if child in seen:
            continue
        seen.add(child)
        reachable_from(db, child, seen)

    return seen


def would_create_cycle(db: Session, food_id, ingredient_id) -> bool:
    """Whether making `ingredient_id` part of `food_id` closes a loop.

    True when the food is already somewhere beneath the ingredient — adding the
    edge would make it its own ancestor.
    """
    if str(food_id) == str(ingredient_id):
        return True

    return str(food_id) in reachable_from(db, ingredient_id)


def link_ingredient(
    db: Session,
    food_id,
    ingredient_id,
    grams_per_reference: float,
    optional: bool = False,
) -> FoodIngredientModel:
    """Record that a food is partly made of another, refusing what cannot hold.

    Every authoring path goes through here — the seeds, the backfills, and any
    endpoint added later — so the graph cannot be broken by whichever one
    forgets to check.
    """
    if grams_per_reference <= 0:
        raise ValueError(
            f"an ingredient needs a positive quantity, got {grams_per_reference}"
        )

    if would_create_cycle(db, food_id, ingredient_id):
        raise IngredientCycleError(
            f"{ingredient_id} already contains {food_id}, directly or through "
            f"another food; adding this edge would make it its own ingredient"
        )

    edge = FoodIngredientModel(
        food_id=str(food_id),
        ingredient_id=str(ingredient_id),
        grams_per_reference=float(grams_per_reference),
        optional=optional,
    )
    db.add(edge)
    db.flush()
    return edge


def depth_of(db: Session, food_id, _depth: int = 0) -> int:
    """How many steps it takes to reach a base food.

    Zero for something you buy. Used to keep the authored data honest rather
    than at request time; the expansion carries its own limit.
    """
    if _depth >= MAX_EXPANSION_DEPTH:
        raise IngredientCycleError(
            f"composition below {food_id} is deeper than {MAX_EXPANSION_DEPTH}; "
            f"the graph is almost certainly looping"
        )

    edges = ingredients_of(db, food_id)
    if not edges:
        return _depth

    return max(depth_of(db, edge.ingredient_id, _depth + 1) for edge in edges)
