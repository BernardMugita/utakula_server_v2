"""The website shop: blends for sale, a cart, and one M-PESA payment for it.

Customers are Utakula app users, signed in with their app login. Each kit is
sized to the buyer exactly as an order from the app is — the same engine, the
same allergy swaps — so a cart is a list of (blend, slot, quantity) and the
grams always come from the server.

A cart is checked out as a basket: one ``blend_orders`` row per kit, so packing
and delivery stay per kit, and one payment for the total carrying the same
``basket_id``. Settling that payment (PaymentController._settle) confirms or
fails every kit in it together.
"""

import uuid
from collections import OrderedDict
from datetime import datetime
from typing import Dict, List, Tuple

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.blend_order_controller import BlendOrderController, ordering_open
from controllers.helpers.blend_delivery import delivery_slot, describe
from controllers.helpers.blend_orders import admin_holidays
from controllers.payment_controller import QUERY_AFTER
from models.athlete_profile_model import AthleteProfileModel
from models.blend_order_model import BlendOrderModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel
from models.payment_history_model import PaymentHistoryModel
from models.user_model import UserModel
from schemas.blend_order_schema import BlendOrderQuoteRequest
from schemas.shop_schema import (
    BasketRead,
    CartItem,
    CheckoutRequest,
    QuoteLine,
    QuoteRequest,
    QuoteResponse,
    ShopBlend,
    ShopMe,
)
from utils import mpesa_client
from utils.enums import BlendOrderStatus, PaymentMethod, PaymentStatus

BLEND_ROLE = "blend"
MAX_KITS = 10


def _raise(response: JSONResponse):
    """Turn the order controller's error response into an HTTPException."""
    import json

    body = json.loads(response.body)
    raise HTTPException(response.status_code, body.get("message") or "Request failed")


class ShopController:

    def __init__(self) -> None:
        self.orders = BlendOrderController()

    # ── Catalogue ──

    def blends(self, db: Session) -> List[ShopBlend]:
        blends = db.scalars(
            select(FoodModel)
            .where(FoodModel.role == BLEND_ROLE, FoodModel.kit_price.isnot(None))
            .order_by(FoodModel.kit_price, FoodModel.name)
        ).all()
        recipes: Dict[str, List[Tuple[FoodModel, float]]] = {b.id: [] for b in blends}
        if blends:
            rows = db.execute(
                select(FoodIngredientModel, FoodModel)
                .join(FoodModel, FoodModel.id == FoodIngredientModel.ingredient_id)
                .where(FoodIngredientModel.food_id.in_(list(recipes)))
                .order_by(FoodIngredientModel.grams_per_reference.desc())
            ).all()
            for line, food in rows:
                recipes[line.food_id].append((food, line.grams_per_reference))
        result = []
        for blend in blends:
            breakdown = (blend.calories.breakdown or {}) if blend.calories else {}
            macro = lambda key: (breakdown.get(key) or {}).get("amount")  # noqa: E731
            recipe = recipes[blend.id]
            result.append(ShopBlend(
                id=blend.id,
                name=blend.name,
                swahili_name=blend.swahili_name,
                description=blend.description,
                image_url=blend.image_url,
                kit_price=float(blend.kit_price),
                kcal=blend.calories.total if blend.calories else None,
                protein_g=macro("protein"),
                carbs_g=macro("carbohydrate"),
                fat_g=macro("fat"),
                in_the_kit=[f.name for f, _ in recipe if not f.is_perishable],
                add_fresh=[f.name for f, _ in recipe if f.is_perishable],
                allergens=blend.allergens or [],
                suitable_for_conditions=blend.suitable_for_conditions or [],
            ))
        return result

    # ── The customer ──

    def me(self, db: Session, current_user: dict) -> ShopMe:
        user = db.get(UserModel, current_user["user_id"])
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
        has_profile = db.scalar(
            select(func.count()).select_from(AthleteProfileModel)
            .where(AthleteProfileModel.user_id == user.id)
        ) > 0
        return ShopMe(
            username=user.username,
            email=user.email,
            has_athlete_profile=has_profile,
            can_order=ordering_open(current_user.get("role")),
        )

    # ── Cart ──

    @staticmethod
    def _merge(items: List[CartItem]) -> "OrderedDict[Tuple[str, str], int]":
        """One line per blend and slot, quantities added up."""
        lines: "OrderedDict[Tuple[str, str], int]" = OrderedDict()
        for item in items:
            key = (item.blend_food_id, item.slot.value)
            lines[key] = lines.get(key, 0) + item.quantity
        if sum(lines.values()) > MAX_KITS:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"A cart holds up to {MAX_KITS} kits")
        return lines

    def _prepare_lines(self, db: Session, request: QuoteRequest, user_id: str):
        """Size every line for this customer. Raises the first line that can't be made."""
        prepared = []
        for (blend_id, slot), quantity in self._merge(request.items).items():
            result = self.orders._prepare(
                db,
                BlendOrderQuoteRequest(blend_food_id=blend_id, slot=slot, session_duration=request.session_duration),
                user_id,
            )
            if isinstance(result, JSONResponse):
                _raise(result)
            prepared.append((result, quantity))
        return prepared

    def quote(self, db: Session, request: QuoteRequest, current_user: dict) -> QuoteResponse:
        if not ordering_open(current_user.get("role")):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Kit orders open soon.")
        prepared = self._prepare_lines(db, request, current_user["user_id"])
        now = datetime.utcnow()
        slot = delivery_slot(now, admin_holidays(db, now))
        lines = [
            QuoteLine(
                blend_food_id=p.blend.id,
                blend_name=p.blend.name,
                image_url=p.blend.image_url,
                slot=p.serving.slot,
                quantity=quantity,
                unit_price=float(p.blend.kit_price),
                line_total=float(p.blend.kit_price) * quantity,
                kcal=round(p.serving.kcal),
                scale=p.serving.scale,
                in_the_kit=[f"{i['grams']:g} g {i['name']}" for i in p.kit.packed],
                add_fresh=[f"{i['grams']:g} g {i['name']}" for i in p.kit.buy_fresh],
                warnings=list(p.serving.warnings),
            )
            for p, quantity in prepared
        ]
        return QuoteResponse(
            lines=lines,
            kits=sum(l.quantity for l in lines),
            total=sum(l.line_total for l in lines),
            currency="KES",
            delivery_estimate=describe(slot),
            delivery_delayed=slot.delayed,
            delivery_delay_note=slot.delay_reason,
        )

    # ── Checkout ──

    async def checkout(self, db: Session, request: CheckoutRequest, current_user: dict) -> BasketRead:
        if not ordering_open(current_user.get("role")):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Kit orders open soon.")
        user_id = str(current_user["user_id"])
        try:
            phone = mpesa_client.normalize_phone(request.phone_number)
            contact = mpesa_client.normalize_phone(request.contact_phone) if request.contact_phone else phone
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))

        if self.orders.payments.pending_prompt(db, user_id) is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "A payment prompt is already on your phone. Finish or cancel it first.",
            )

        prepared = self._prepare_lines(db, request, user_id)
        basket_id = str(uuid.uuid4())
        total = 0
        kits = 0
        for p, quantity in prepared:
            # Daraja takes whole shillings.
            price = int(round(float(p.blend.kit_price)))
            for _ in range(quantity):
                db.add(BlendOrderModel(
                    user_id=user_id,
                    basket_id=basket_id,
                    blend_food_id=p.blend.id,
                    status=BlendOrderStatus.AWAITING_PAYMENT,
                    blend_name=p.blend.name,
                    slot=p.serving.slot,
                    scale=p.serving.scale,
                    kcal=p.serving.kcal,
                    macros=p.serving.macros,
                    packed_items=p.kit.packed,
                    buy_fresh=p.kit.buy_fresh,
                    instructions=p.kit.instructions,
                    warnings=list(p.serving.warnings),
                    container_ml=p.kit.container_ml,
                    amount=price,
                    currency="KES",
                    delivery_address=request.delivery_address.strip(),
                    delivery_notes=(request.delivery_notes or "").strip() or None,
                    contact_phone=contact,
                ))
                total += price
                kits += 1

        payment = PaymentHistoryModel(
            user_id=user_id,
            basket_id=basket_id,
            payment_method=PaymentMethod.MPESA,
            payment_status=PaymentStatus.PENDING,
            amount=total,
            currency="KES",
            payment_metadata={"phone": mpesa_client.mask_phone(phone), "kits": kits},
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        description = prepared[0][0].blend.name if kits == 1 else f"{kits} blend kits"
        push = await self.orders.payments.push_prompt(db, payment, phone, description)
        if isinstance(push, JSONResponse):
            for order in self._basket_orders(db, basket_id):
                order.status = BlendOrderStatus.PAYMENT_FAILED
            db.commit()
            _raise(push)

        read = self._read(db, basket_id, payment)
        read.message = push.customer_message
        return read

    # ── After checkout ──

    @staticmethod
    def _basket_orders(db: Session, basket_id: str) -> List[BlendOrderModel]:
        return list(db.scalars(
            select(BlendOrderModel).where(BlendOrderModel.basket_id == basket_id)
            .order_by(BlendOrderModel.created_at, BlendOrderModel.id)
        ))

    def _read(self, db: Session, basket_id: str, payment: PaymentHistoryModel) -> BasketRead:
        orders = self._basket_orders(db, basket_id)
        first = orders[0] if orders else None
        return BasketRead(
            basket_id=basket_id,
            payment_id=payment.id,
            payment_status=payment.payment_status.value,
            receipt=payment.payment_reference,
            failure_reason=payment.failure_reason,
            total=float(payment.amount),
            currency=payment.currency or "KES",
            kits=len(orders),
            delivery_label=self.orders._payload(first, payment)["delivery_label"] if first else None,
            orders=[self.orders._payload(o, payment) for o in orders],
        )

    async def basket(self, db: Session, basket_id: str, current_user: dict) -> BasketRead:
        payment = db.scalar(
            select(PaymentHistoryModel)
            .where(PaymentHistoryModel.basket_id == basket_id)
            .order_by(PaymentHistoryModel.created_at.desc())
        )
        # "Not yours" and "does not exist" answer the same.
        if payment is None or str(payment.user_id) != str(current_user["user_id"]):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Basket not found")
        if (
            payment.payment_status == PaymentStatus.PENDING
            and payment.provider_request_id
            and datetime.utcnow() - payment.created_at >= QUERY_AFTER
        ):
            # A late or lost callback: ask Daraja, as the app's poll does.
            await self.orders.payments.reconcile(db, payment)
            db.refresh(payment)
        return self._read(db, basket_id, payment)

    def history(self, db: Session, current_user: dict) -> List[dict]:
        orders = list(db.scalars(
            select(BlendOrderModel)
            .where(BlendOrderModel.user_id == str(current_user["user_id"]))
            .order_by(BlendOrderModel.created_at.desc())
            .limit(50)
        ))
        payments = self.orders._payments_for(db, [o.id for o in orders])
        return [self.orders._payload(o, payments.get(o.id)) for o in orders]
