"""The cost of a kit, worked out the same way wherever it is shown.

A kit costs:

* its **packed ingredients** — grams × what that food costs per gram. The fresh
  ones (``is_perishable``) are bought by the customer, so they cost Utakula
  nothing and are left out;
* every active **per-kit cost** — container, sachets, card, delivery;
* every active **percentage cost** — M-PESA's share and the like — taken off
  the price the customer paid.

A food costs per gram what was last paid for it per kilogram, ÷ 1000. A food
with no price of its own but a recipe — flour → chapati — costs what its
ingredients cost for one reference portion, ÷ that portion. A food with
neither is *missing*: it is costed at nothing and reported, so a margin is
never quietly overstated without saying so.

Costs are a history (``ingredient_costs``), so ``Costing(at=...)`` prices
everything as it stood at that moment. Per-kit and percentage costs have no
history: today's are applied to every order.
"""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.costing_model import (
    CostBasis,
    CostingSettingModel,
    CostItemModel,
    IngredientCostModel,
)
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel

DEFAULT_TARGET_MARGIN = 40.0
TARGET_MARGIN_KEY = "target_margin_percent"


def target_margin(db: Session) -> float:
    row = db.get(CostingSettingModel, TARGET_MARGIN_KEY)
    try:
        return float(row.value) if row else DEFAULT_TARGET_MARGIN
    except ValueError:
        return DEFAULT_TARGET_MARGIN


@dataclass
class Line:
    food_id: str
    name: str
    grams: float
    cost_per_kg: Optional[float]  # None when missing
    source: str                    # direct | recipe | missing | fresh
    cost: float                    # KES, 0 when missing or fresh
    optional: bool = False


@dataclass
class KitCost:
    lines: List[Line]
    ingredients: float
    per_kit: List[Tuple[str, float]]
    percent: List[Tuple[str, float, float]]  # name, percent, KES on this price
    price: Optional[float]
    total: float
    missing: List[str] = field(default_factory=list)

    @property
    def margin(self) -> Optional[float]:
        return None if self.price is None else self.price - self.total

    @property
    def margin_percent(self) -> Optional[float]:
        if not self.price:
            return None
        return (self.price - self.total) / self.price * 100


class Costing:
    """Prices foods and kits as of ``at`` (default: now). Load once, cost many."""

    def __init__(self, db: Session, at: Optional[datetime] = None, *, history: bool = False):
        self.db = db
        self.at = at or datetime.utcnow()
        # food_id → sorted [(effective_from, cost_per_kg)]
        self._history: Dict[str, List[Tuple[datetime, float]]] = defaultdict(list)
        query = select(IngredientCostModel).order_by(IngredientCostModel.effective_from)
        if not history:
            query = query.where(IngredientCostModel.effective_from <= self.at)
        for row in db.scalars(query):
            self._history[row.food_id].append((row.effective_from, float(row.cost_per_kg)))
        self._dates = {fid: [d for d, _ in rows] for fid, rows in self._history.items()}

        self._recipes: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
        for line in db.scalars(select(FoodIngredientModel)):
            self._recipes[line.food_id].append((line.ingredient_id, line.grams_per_reference))
        self._foods: Dict[str, FoodModel] = {f.id: f for f in db.scalars(select(FoodModel))}

        items = list(db.scalars(select(CostItemModel).where(CostItemModel.is_active.is_(True))))
        self.per_kit = [(i.name, float(i.amount)) for i in items if i.basis == CostBasis.PER_KIT]
        self.percent = [(i.name, float(i.amount)) for i in items if i.basis == CostBasis.PERCENT_OF_PRICE]

    # ── Foods ──

    def direct_cost_per_kg(self, food_id: str, at: Optional[datetime] = None) -> Optional[float]:
        rows = self._history.get(food_id)
        if not rows:
            return None
        index = bisect_right(self._dates[food_id], at or self.at) - 1
        return rows[index][1] if index >= 0 else None

    def cost_per_gram(self, food_id: str, at: Optional[datetime] = None,
                      _seen: Optional[set] = None) -> Tuple[Optional[float], str]:
        """(KES per gram, source), where source is direct, recipe or missing."""
        direct = self.direct_cost_per_kg(food_id, at)
        if direct is not None:
            return direct / 1000, "direct"
        recipe = self._recipes.get(food_id)
        food = self._foods.get(food_id)
        seen = _seen or set()
        if recipe and food and food_id not in seen:
            seen = seen | {food_id}
            total = 0.0
            for ingredient_id, grams in recipe:
                per_gram, source = self.cost_per_gram(ingredient_id, at, seen)
                if per_gram is None:
                    return None, "missing"
                total += per_gram * grams
            return total / (food.reference_portion_grams or 100), "recipe"
        return None, "missing"

    # ── Kits ──

    def kit(self, items: Iterable[dict], price: Optional[float], at: Optional[datetime] = None) -> KitCost:
        """Cost a kit from ``[{food_id, name, grams, optional?, fresh?}]``."""
        lines: List[Line] = []
        missing: List[str] = []
        for item in items:
            if item.get("fresh"):
                lines.append(Line(item["food_id"], item["name"], float(item["grams"]), None, "fresh", 0.0,
                                  bool(item.get("optional"))))
                continue
            per_gram, source = self.cost_per_gram(item["food_id"], at)
            if per_gram is None:
                missing.append(item["name"])
            lines.append(Line(
                item["food_id"], item["name"], float(item["grams"]),
                None if per_gram is None else round(per_gram * 1000, 2),
                source, round((per_gram or 0) * float(item["grams"]), 2), bool(item.get("optional")),
            ))
        ingredients = round(sum(l.cost for l in lines), 2)
        percent = [(name, pct, round((price or 0) * pct / 100, 2)) for name, pct in self.percent]
        total = round(ingredients + sum(a for _, a in self.per_kit) + sum(a for _, _, a in percent), 2)
        return KitCost(lines, ingredients, list(self.per_kit), percent, price, total, missing)

    def blend(self, blend: FoodModel) -> KitCost:
        """A blend's standard dose, as its recipe stands, at its current kit price."""
        items = [
            {
                "food_id": ingredient_id,
                "name": self._foods[ingredient_id].name if ingredient_id in self._foods else "Unknown",
                "grams": grams,
                "fresh": bool(getattr(self._foods.get(ingredient_id), "is_perishable", False)),
            }
            for ingredient_id, grams in self._recipes.get(blend.id, [])
        ]
        price = float(blend.kit_price) if blend.kit_price is not None else None
        return self.kit(items, price)

    def order(self, order) -> KitCost:
        """A placed order: what was actually packed, at prices on the day it was paid."""
        at = order.paid_at or order.created_at or self.at
        items = [dict(item) for item in (order.packed_items or [])]
        return self.kit(items, float(order.amount), at)

    def suggested_price(self, cost: KitCost, margin_percent: float) -> Optional[int]:
        """The kit price that leaves ``margin_percent`` after every cost, rounded up to KES 10."""
        fixed = cost.ingredients + sum(a for _, a in cost.per_kit)
        share = (margin_percent + sum(p for _, p in self.percent)) / 100
        if share >= 1:
            return None
        price = fixed / (1 - share)
        return int(-(-price // 10) * 10)


def as_decimal(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))
