"""The website shop: catalogue, a cart quoted for its buyer, one payment for it.

Runs the real controllers against an in-memory database with Daraja faked, as
the single-kit order tests do, and reuses their fixtures.
"""

import asyncio

import pytest
from fastapi import HTTPException

from controllers.admin_revenue_controller import AdminRevenueController
from controllers.blend_order_controller import BlendOrderController
from controllers.payment_controller import PaymentController
from controllers.shop_controller import ShopController
from models.alert_model import AlertModel
from models.blend_order_model import BlendOrderModel
from models.payment_history_model import PaymentHistoryModel
from models.user_model import UserModel
from schemas.shop_schema import CheckoutRequest, QuoteRequest
from tests.test_blend_orders import (  # noqa: F401  fixtures
    USER,
    OTHER,
    _food,
    daraja,
    db,
    kiini,
    ordering_open,
    pushes,
)
from tests.test_payments import TOKEN, callback
from utils.enums import BlendOrderStatus, PaymentStatus
from utils.mpesa_client import MpesaError

shop = ShopController()
payments = PaymentController()


@pytest.fixture
def nguvu(db, kiini):
    oats = _food(db, "Oats (Nguvu)", 380, 13)
    blend = _food(db, "Nguvu", 400, 20, role="blend", price=400, portion=300)
    from models.food_ingredient_model import FoodIngredientModel
    db.add(FoodIngredientModel(food_id=blend.id, ingredient_id=oats.id, grams_per_reference=60))
    _food(db, "Unpriced Blend", 300, 10, role="blend", price=None)
    db.add_all([
        UserModel(id=USER["user_id"], username="ann", email="ann@x.ke"),
        UserModel(id=OTHER["user_id"], username="ben", email="ben@x.ke"),
    ])
    db.commit()
    return blend


def cart(kiini_id, nguvu_id, **extra):
    return {
        "items": [
            {"blend_food_id": kiini_id, "slot": "post", "quantity": 2},
            {"blend_food_id": nguvu_id, "slot": "pre", "quantity": 1},
        ],
        **extra,
    }


def checkout(db, kiini, nguvu, user=USER, **extra):
    request = CheckoutRequest(**cart(kiini.id, nguvu.id, phone_number="0712 345 678",
                                     delivery_address="Apt 4B, Riverside Drive", **extra))
    return asyncio.run(shop.checkout(db, request, user))


def test_catalogue_lists_what_is_on_sale(db, kiini, nguvu):
    blends = {b.name: b for b in shop.blends(db)}
    assert list(blends) == ["Nguvu", "Kiini"]  # cheapest first; the unpriced one is hidden
    assert blends["Kiini"].in_the_kit == ["Rolled Oats", "Skim Milk Powder"]
    assert blends["Kiini"].add_fresh == ["Whole Milk", "Banana"]
    assert blends["Kiini"].kit_price == 450


def test_quote_sizes_and_prices_the_cart(db, kiini, nguvu):
    request = QuoteRequest(items=[
        {"blend_food_id": kiini.id, "slot": "post", "quantity": 1},
        {"blend_food_id": nguvu.id, "slot": "pre", "quantity": 1},
        {"blend_food_id": kiini.id, "slot": "post", "quantity": 1},  # merged with the first
    ])
    quote = shop.quote(db, request, USER)
    assert [(l.blend_name, l.quantity) for l in quote.lines] == [("Kiini", 2), ("Nguvu", 1)]
    assert (quote.kits, quote.total) == (3, 1300)
    assert quote.lines[0].add_fresh  # the fresh items, in grams for this buyer
    assert quote.delivery_estimate.endswith("12:00–20:00")


def test_cart_size_is_capped(db, kiini, nguvu):
    request = QuoteRequest(items=[{"blend_food_id": kiini.id, "slot": "post", "quantity": 6},
                                  {"blend_food_id": nguvu.id, "slot": "pre", "quantity": 5}])
    with pytest.raises(HTTPException) as err:
        shop.quote(db, request, USER)
    assert err.value.status_code == 422


def test_shop_is_closed_until_ordering_opens(db, kiini, nguvu, daraja, monkeypatch):
    monkeypatch.delenv("BLEND_ORDERS_ENABLED")
    with pytest.raises(HTTPException) as err:
        checkout(db, kiini, nguvu)
    assert err.value.status_code == 403
    assert daraja.pushes == []


def test_one_payment_pays_for_every_kit(db, kiini, nguvu, daraja, pushes):
    basket = checkout(db, kiini, nguvu)
    assert (basket.kits, basket.total, basket.payment_status) == (3, 1300, "pending")
    assert [o["status"] for o in basket.orders] == ["awaiting_payment"] * 3
    assert daraja.pushes == [{**daraja.pushes[0], "amount": 1300, "description": "3 blend kits"}]

    payment = db.query(PaymentHistoryModel).one()
    assert payment.blend_order_id is None and payment.basket_id == basket.basket_id

    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=1300, receipt="SKB1"), db)

    paid = asyncio.run(shop.basket(db, basket.basket_id, USER))
    assert paid.payment_status == "completed" and paid.receipt == "SKB1"
    assert {o["status"] for o in paid.orders} == {"confirmed"}
    # They travel together.
    assert len({o["delivery_window_start"] for o in paid.orders}) == 1
    # One message for the cart, not one per kit.
    assert [title for _, title, _ in pushes] == ["3 kits ordered"]
    assert db.query(AlertModel).count() == 1


def test_admin_sees_each_kit_with_the_cart_payment(db, kiini, nguvu, daraja):
    # The shared fixture leaves out the tables only the revenue summary reads.
    from models.costing_model import CostingSettingModel, CostItemModel, IngredientCostModel
    from models.models import Base
    Base.metadata.create_all(bind=db.get_bind(), tables=[
        IngredientCostModel.__table__, CostItemModel.__table__, CostingSettingModel.__table__,
    ])
    checkout(db, kiini, nguvu)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=1300, receipt="SKB1"), db)
    orders = db.query(BlendOrderModel).all()
    found = BlendOrderController._payments_for(db, [o.id for o in orders])
    assert {p.payment_reference for p in found.values()} == {"SKB1"} and len(found) == 3
    summary = AdminRevenueController().summary(db, months=1)
    assert (summary.totals.blend_kits, summary.totals.subscriptions) == (1300, 0)
    assert summary.months[-1].kit_orders == 3
    [row] = AdminRevenueController().payments(db, kind="blend kit")
    assert row.item == "3 kits: Kiini, Nguvu"


def test_a_cancelled_prompt_fails_every_kit(db, kiini, nguvu, daraja, pushes):
    basket = checkout(db, kiini, nguvu)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", code=1032), db)
    failed = asyncio.run(shop.basket(db, basket.basket_id, USER))
    assert failed.payment_status == "failed"
    assert {o["status"] for o in failed.orders} == {"payment_failed"}
    assert [title for _, title, _ in pushes] == ["Payment didn't go through"]


def test_an_unreachable_mpesa_fails_the_kits(db, kiini, nguvu, daraja):
    daraja.push_error = MpesaError("System busy")
    with pytest.raises(HTTPException):
        checkout(db, kiini, nguvu)
    assert {o.status for o in db.query(BlendOrderModel)} == {BlendOrderStatus.PAYMENT_FAILED}
    assert db.query(PaymentHistoryModel).one().payment_status == PaymentStatus.FAILED


def test_one_prompt_at_a_time(db, kiini, nguvu, daraja):
    checkout(db, kiini, nguvu)
    with pytest.raises(HTTPException) as err:
        checkout(db, kiini, nguvu)
    assert err.value.status_code == 409
    assert len(daraja.pushes) == 1


def test_a_basket_is_only_its_owners(db, kiini, nguvu, daraja):
    basket = checkout(db, kiini, nguvu)
    with pytest.raises(HTTPException) as err:
        asyncio.run(shop.basket(db, basket.basket_id, OTHER))
    assert err.value.status_code == 404


def test_order_history_and_me(db, kiini, nguvu, daraja):
    checkout(db, kiini, nguvu)
    assert len(shop.history(db, USER)) == 3
    assert shop.history(db, OTHER) == []
    me = shop.me(db, USER)
    assert (me.username, me.has_athlete_profile, me.can_order) == ("ann", False, True)


def test_status_is_public(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes import shop_routes

    app = FastAPI()
    app.include_router(shop_routes.router)
    client = TestClient(app)
    assert client.get("/shop/status").json() == {"ordering_open": True}
    monkeypatch.delenv("BLEND_ORDERS_ENABLED")
    assert client.get("/shop/status").json() == {"ordering_open": False}
    assert client.get("/shop/me").status_code == 401
