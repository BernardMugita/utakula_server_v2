"""Costing for the admin site: ingredient prices, per-kit costs, blend margins.

The arithmetic lives in controllers.helpers.costing, shared with the revenue
summary, so a blend's margin here and its profit there cannot disagree.
"""

from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Set

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers.costing import TARGET_MARGIN_KEY, Costing, KitCost, target_margin
from models.blend_order_model import BlendOrderModel
from models.costing_model import CostBasis, CostingSettingModel, CostItemModel, IngredientCostModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel
from schemas.admin_schema import (
    BLEND_ROLE,
    BlendCosting,
    CostHistoryRow,
    CostItemRequest,
    CostItemRow,
    CostingSettings,
    IngredientCostRequest,
    IngredientCostRow,
    KitCostLine,
)
from utils.enums import BlendOrderStatus

PAID = (BlendOrderStatus.CONFIRMED, BlendOrderStatus.OUT_FOR_DELIVERY, BlendOrderStatus.DELIVERED)


def _kit_lines(cost: KitCost) -> List[KitCostLine]:
    return [
        KitCostLine(food_id=l.food_id, name=l.name, grams=round(l.grams, 1), cost_per_kg=l.cost_per_kg,
                    source=l.source, cost=l.cost, optional=l.optional)
        for l in cost.lines
    ]


class AdminCostingController:

    # ── Ingredients ──

    def _blend_ingredients(self, db: Session) -> Dict[str, Set[str]]:
        """food_id → names of the blends it ends up in, through recipes at any depth."""
        recipes: Dict[str, List[str]] = defaultdict(list)
        for line in db.scalars(select(FoodIngredientModel)):
            recipes[line.food_id].append(line.ingredient_id)
        used: Dict[str, Set[str]] = defaultdict(set)
        for blend in db.scalars(select(FoodModel).where(FoodModel.role == BLEND_ROLE)):
            stack, seen = list(recipes.get(blend.id, [])), set()
            while stack:
                food_id = stack.pop()
                if food_id in seen:
                    continue
                seen.add(food_id)
                used[food_id].add(blend.name)
                stack.extend(recipes.get(food_id, []))
        return used

    def ingredients(self, db: Session, scope: str = "blends") -> List[IngredientCostRow]:
        costing = Costing(db)
        used = self._blend_ingredients(db)
        latest: Dict[str, IngredientCostModel] = {}
        counts: Dict[str, int] = defaultdict(int)
        now = datetime.utcnow()
        for row in db.scalars(select(IngredientCostModel).order_by(IngredientCostModel.effective_from)):
            counts[row.food_id] += 1
            if row.effective_from <= now:
                latest[row.food_id] = row
        foods = db.scalars(select(FoodModel).where(FoodModel.role.is_distinct_from(BLEND_ROLE)).order_by(FoodModel.name))
        rows = []
        for food in foods:
            if scope == "blends" and food.id not in used and food.id not in counts:
                continue
            per_gram, source = costing.cost_per_gram(food.id)
            current = latest.get(food.id)
            rows.append(IngredientCostRow(
                food_id=food.id,
                name=food.name,
                image_url=food.image_url,
                is_perishable=bool(food.is_perishable),
                is_plannable=bool(food.is_plannable),
                cost_per_kg=None if per_gram is None else round(per_gram * 1000, 2),
                source=source,
                effective_from=current.effective_from if current else None,
                supplier=current.supplier if current else None,
                price_changes=counts.get(food.id, 0),
                used_in=sorted(used.get(food.id, set())),
            ))
        return rows

    def _food(self, db: Session, food_id: str) -> FoodModel:
        food = db.get(FoodModel, food_id)
        if food is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Food not found")
        return food

    def history(self, db: Session, food_id: str) -> List[CostHistoryRow]:
        self._food(db, food_id)
        rows = db.scalars(
            select(IngredientCostModel)
            .where(IngredientCostModel.food_id == food_id)
            .order_by(IngredientCostModel.effective_from.desc())
        )
        return [
            CostHistoryRow(id=r.id, cost_per_kg=float(r.cost_per_kg), effective_from=r.effective_from,
                           supplier=r.supplier, note=r.note, created_at=r.created_at)
            for r in rows
        ]

    def set_cost(self, db: Session, food_id: str, request: IngredientCostRequest) -> List[CostHistoryRow]:
        self._food(db, food_id)
        when = request.effective_from or datetime.utcnow()
        clash = db.scalar(select(IngredientCostModel.id).where(
            IngredientCostModel.food_id == food_id, IngredientCostModel.effective_from == when,
        ))
        if clash:
            raise HTTPException(status.HTTP_409_CONFLICT, "There is already a price from that moment")
        db.add(IngredientCostModel(
            food_id=food_id, cost_per_kg=request.cost_per_kg, effective_from=when,
            supplier=request.supplier, note=request.note,
        ))
        db.commit()
        return self.history(db, food_id)

    def delete_cost(self, db: Session, cost_id: str) -> None:
        row = db.get(IngredientCostModel, cost_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Price not found")
        db.delete(row)
        db.commit()

    # ── Per-kit costs ──

    def items(self, db: Session) -> List[CostItemRow]:
        rows = db.scalars(select(CostItemModel).order_by(CostItemModel.basis, CostItemModel.name))
        return [CostItemRow(id=r.id, name=r.name, amount=float(r.amount), basis=r.basis, is_active=r.is_active)
                for r in rows]

    def _check_item(self, request: CostItemRequest) -> None:
        if request.basis == CostBasis.PERCENT_OF_PRICE and request.amount > 100:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A percentage cannot be over 100")

    def create_item(self, db: Session, request: CostItemRequest) -> CostItemRow:
        self._check_item(request)
        row = CostItemModel(name=request.name, amount=request.amount, basis=request.basis,
                            is_active=request.is_active)
        db.add(row)
        db.commit()
        return CostItemRow(id=row.id, name=row.name, amount=float(row.amount), basis=row.basis,
                           is_active=row.is_active)

    def update_item(self, db: Session, item_id: str, request: CostItemRequest) -> CostItemRow:
        self._check_item(request)
        row = db.get(CostItemModel, item_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Cost not found")
        row.name, row.amount, row.basis, row.is_active = request.name, request.amount, request.basis, request.is_active
        db.commit()
        return CostItemRow(id=row.id, name=row.name, amount=float(row.amount), basis=row.basis,
                           is_active=row.is_active)

    def delete_item(self, db: Session, item_id: str) -> None:
        row = db.get(CostItemModel, item_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Cost not found")
        db.delete(row)
        db.commit()

    # ── Settings ──

    def settings(self, db: Session) -> CostingSettings:
        return CostingSettings(target_margin_percent=target_margin(db))

    def save_settings(self, db: Session, request: CostingSettings) -> CostingSettings:
        row = db.get(CostingSettingModel, TARGET_MARGIN_KEY)
        value = f"{request.target_margin_percent:g}"
        if row is None:
            db.add(CostingSettingModel(key=TARGET_MARGIN_KEY, value=value))
        else:
            row.value = value
        db.commit()
        return self.settings(db)

    # ── Blends ──

    def blends(self, db: Session) -> List[BlendCosting]:
        now_costing = Costing(db)
        history_costing = Costing(db, history=True)
        target = target_margin(db)

        realised: Dict[str, List[float]] = defaultdict(lambda: [0, 0.0, 0.0])
        for order in db.scalars(select(BlendOrderModel).where(BlendOrderModel.status.in_(PAID))):
            cost = history_costing.order(order)
            entry = realised[order.blend_food_id]
            entry[0] += 1
            entry[1] += float(order.amount)
            entry[2] += cost.total

        result = []
        for blend in db.scalars(select(FoodModel).where(FoodModel.role == BLEND_ROLE).order_by(FoodModel.name)):
            cost = now_costing.blend(blend)
            orders, revenue, spent = realised.get(blend.id, [0, 0.0, 0.0])
            margin_pct = cost.margin_percent
            result.append(BlendCosting(
                blend_id=blend.id,
                name=blend.name,
                image_url=blend.image_url,
                kit_price=cost.price,
                lines=_kit_lines(cost),
                ingredients_cost=cost.ingredients,
                per_kit=[{"name": n, "amount": a} for n, a in cost.per_kit],
                percent=[{"name": n, "percent": p, "amount": a} for n, p, a in cost.percent],
                total_cost=cost.total,
                margin=None if cost.margin is None else round(cost.margin, 2),
                margin_percent=None if margin_pct is None else round(margin_pct, 1),
                target_margin_percent=target,
                below_target=margin_pct is not None and margin_pct < target,
                suggested_price=now_costing.suggested_price(cost, target),
                missing=cost.missing,
                paid_orders=int(orders),
                realised_revenue=round(revenue, 2),
                realised_cost=round(spent, 2),
                realised_profit=round(revenue - spent, 2),
            ))
        return result
