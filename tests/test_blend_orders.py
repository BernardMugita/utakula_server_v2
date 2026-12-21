"""Ordering a blend kit, end to end, with Daraja stubbed out.

The delivery cut-off and the kit split are pure and tested directly. The order
flow runs the real controllers against an in-memory database, with the same
fake Daraja the tier checkout tests use.
"""

import asyncio
import json
import types
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.blend_order_controller import BlendOrderController
from controllers.helpers import push
from models.dietary_profile_model import DietaryProfileModel
from models.alert_model import AlertModel
from controllers.helpers.blend_delivery import delivery_slot, describe, statutory_holidays
from controllers.helpers.blend_kit import pack_kit
from controllers.helpers.blend_orders import confirm_order
from controllers.payment_controller import PaymentController
from models.athlete_profile_model import AthleteProfileModel
from models.blend_notification_log_model import BlendNotificationLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.delivery_holiday_model import DeliveryHolidayModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.membership_model import MembershipModel
from models.models import Base
from models.pantry_item_model import PantryItemModel
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from schemas.blend_order_schema import (
    AdminBlendOrderStatusRequest,
    AdminHolidayRequest,
    AdminSetKitPriceRequest,
    BlendOrderCheckoutRequest,
    BlendOrderGet,
    BlendOrderQuoteRequest,
    BlendOrderRead,
)
from schemas.payment_schema import PaymentRead
from tests.test_payments import TOKEN, FakeDaraja, callback
from utils import mpesa_client
from utils.enums import BlendOrderStatus, BlendSlot, PaymentStatus
from utils.mpesa_client import MpesaError

USER = {"user_id": "11111111-1111-4111-8111-111111111111"}
OTHER = {"user_id": "22222222-2222-4222-8222-222222222222"}
ADMIN = {"user_id": "33333333-3333-4333-8333-333333333333", "role": "admin"}


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm)


# ---------------------------------------------------------------------------
# Delivery cut-off (Nairobi is UTC+3 all year)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("paid_utc, day, same_day", [
    (utc(2026, 10, 5, 5, 0), date(2026, 10, 5), True),     # 08:00 local
    (utc(2026, 10, 5, 8, 59), date(2026, 10, 5), True),    # 11:59 local
    (utc(2026, 10, 5, 9, 0), date(2026, 10, 6), False),    # 12:00 local: after the cut-off
    (utc(2026, 10, 5, 16, 0), date(2026, 10, 6), False),   # 19:00 local
    (utc(2026, 10, 5, 22, 30), date(2026, 10, 6), True),   # 01:30 local on the 6th
])
def test_cut_off_is_noon_in_nairobi(paid_utc, day, same_day):
    slot = delivery_slot(paid_utc)
    assert slot.day == day
    assert slot.same_day is same_day
    # 12:00–20:00 Nairobi, stored as UTC.
    assert slot.starts_at == datetime.combine(day, datetime.min.time()) + timedelta(hours=9)
    assert slot.ends_at == datetime.combine(day, datetime.min.time()) + timedelta(hours=17)


def test_window_is_described_relative_to_today():
    now = utc(2026, 10, 5, 6)
    assert describe(delivery_slot(utc(2026, 10, 5, 6)), now=now) == "Today, 12:00–20:00"
    assert describe(delivery_slot(utc(2026, 10, 5, 10)), now=now) == "Tomorrow, 12:00–20:00"
    assert describe(delivery_slot(utc(2026, 10, 5, 10)), now=now + timedelta(days=3)) == "Tue 6 Oct, 12:00–20:00"


# ---------------------------------------------------------------------------
# Splitting a serving into a kit
# ---------------------------------------------------------------------------


def ing(name, grams, perishable=False, optional=False):
    return {"name": name, "food_id": f"id-{name}", "grams_scaled": grams,
            "perishable": perishable, "optional": optional}


def test_kit_packs_shelf_stable_and_lists_perishables():
    kit = pack_kit("Kiini", "post", [
        ing("Rolled Oats", 35), ing("Banana", 100, perishable=True),
        ing("Whole Milk", 200, perishable=True), ing("Honey", 10),
    ])
    assert [i["name"] for i in kit.packed] == ["Rolled Oats", "Honey"]
    assert [i["name"] for i in kit.buy_fresh] == ["Banana", "Whole Milk"]
    card = " ".join(kit.instructions)
    assert "100 g Banana and 200 g Whole Milk" in card
    assert "within 30 minutes of finishing" in card
    assert "more than the container holds" not in card
    assert kit.shake_ml == 345


@pytest.mark.parametrize("milk, container, label", [
    (440, 500, "500 ml"),   # 500 ml exactly
    (441, 1000, "1 litre"),
    (940, 1000, "1 litre"),
])
def test_kit_gets_the_smallest_container_the_dose_fits(milk, container, label):
    kit = pack_kit("Nguvu", "pre", [ing("Rolled Oats", 60), ing("Whole Milk", milk, perishable=True)])
    assert kit.container_ml == container
    card = " ".join(kit.instructions)
    assert f"Utakula {label} container" in card
    assert "more than the container holds" not in card
    assert "before you train" in card


def test_card_warns_only_when_the_dose_outgrows_the_litre():
    kit = pack_kit("Safari", "post", [ing("Rolled Oats", 60), ing("Whole Milk", 980, perishable=True)])
    assert kit.container_ml == 1000
    assert any("about 1040 ml" in line for line in kit.instructions)


def test_ginger_ships_in_its_own_sachet():
    ginger = {**ing("Ginger", 3, optional=True), "sealed_separately": True}
    kit = pack_kit("Safari", "post", [ing("Dried Dates", 30), ginger])
    assert kit.packed[1]["sealed_separately"] is True
    assert "Ginger comes in its own sachet." in kit.instructions
    assert any(line.startswith("Optional: Ginger") for line in kit.instructions)


def test_card_mentions_optional_items_and_carries_warnings():
    kit = pack_kit("Mwendo", "pre", [ing("Rolled Oats", 30), ing("Salt", 0.5, optional=True)],
                   warnings=["Swapped groundnuts out."])
    assert kit.packed[1]["optional"] is True
    assert any(line.startswith("Optional: Salt") for line in kit.instructions)
    assert kit.instructions[-1] == "Swapped groundnuts out."
    assert any("tip it all into a blender" in line for line in kit.instructions)


# ---------------------------------------------------------------------------
# The order flow
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    # Several tables default updated_at with MySQL's ON UPDATE clause, which
    # SQLite cannot parse. Nothing here reads updated_at.
    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        DietaryProfileModel.__table__,
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        FoodModel.__table__, CalorieModel.__table__, FoodIngredientModel.__table__,
        PantryItemModel.__table__, UserMetricsModel.__table__, AthleteProfileModel.__table__,
        BlendOrderModel.__table__, PaymentHistoryModel.__table__,
        DeliveryHolidayModel.__table__, BlendNotificationLogModel.__table__,
        AlertModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _food(db, name, kcal, protein, *, perishable=False, role=None, price=None, portion=100):
    food = FoodModel(
        name=name, macro_nutrient="Protein", meal_type=MealTypeEnum.BEVERAGE,
        reference_portion_grams=portion, role=role, is_perishable=perishable,
        kit_price=price, allergens=[],
    )
    db.add(food)
    db.flush()
    db.add(CalorieModel(food_id=food.id, total=kcal, breakdown={
        "protein": {"amount": protein, "calories": protein * 4, "unit": "g"},
        "carbohydrate": {"amount": 10, "calories": 40, "unit": "g"},
        "fat": {"amount": 2, "calories": 18, "unit": "g"},
        "fiber": {"amount": 1, "calories": 2, "unit": "g"},
    }))
    return food


@pytest.fixture
def kiini(db):
    oats = _food(db, "Rolled Oats", 380, 13)
    banana = _food(db, "Banana", 89, 1, perishable=True)
    milk = _food(db, "Whole Milk", 61, 3, perishable=True)
    powder = _food(db, "Skim Milk Powder", 362, 36)
    blend = _food(db, "Kiini", 500, 25, role="blend", price=450, portion=350)
    for food, grams in ((oats, 35), (banana, 100), (milk, 200), (powder, 15)):
        db.add(FoodIngredientModel(food_id=blend.id, ingredient_id=food.id, grams_per_reference=grams))
    db.commit()
    return blend


@pytest.fixture
def daraja(monkeypatch):
    fake = FakeDaraja()
    monkeypatch.setattr(mpesa_client, "stk_push", fake.stk_push)
    monkeypatch.setattr(mpesa_client, "stk_query", fake.stk_query)
    monkeypatch.setattr(mpesa_client, "load_config", lambda: types.SimpleNamespace(callback_token=TOKEN))
    return fake


@pytest.fixture(autouse=True)
def ordering_open(monkeypatch):
    """The suite exercises the live flow; the coming-soon gate has its own tests."""
    monkeypatch.setenv("BLEND_ORDERS_ENABLED", "true")


@pytest.fixture(autouse=True)
def pushes(monkeypatch):
    """Every push the code under test sends, as (user_id, title, body)."""
    sent = []
    monkeypatch.setattr(push, "send_push",
                        lambda db, uid, title, body, data=None: sent.append((uid, title, body)) or True)
    return sent


orders = BlendOrderController()
payments = PaymentController()


def body_of(response):
    if hasattr(response, "body"):
        return response.status_code, json.loads(response.body)
    return 200, response


def place(db, blend, user=USER, **overrides):
    request = BlendOrderCheckoutRequest(**{
        "blend_food_id": blend.id, "slot": BlendSlot.POST,
        "phone_number": "0712 345 678", "delivery_address": "Apt 4B, Riverside Drive, Westlands",
        **overrides,
    })
    return body_of(asyncio.run(orders.checkout(db, request, user)))


def get(db, order_id, user=USER):
    return body_of(asyncio.run(orders.get_order(db, BlendOrderGet(order_id=order_id), user)))


def test_quote_splits_the_kit_and_prices_it(db, kiini):
    code, body = body_of(orders.quote(db, BlendOrderQuoteRequest(blend_food_id=kiini.id, slot="post"), USER))
    assert code == 200
    quote = body["payload"]
    assert {i["name"] for i in quote["packed_items"]} == {"Rolled Oats", "Skim Milk Powder"}
    assert {i["name"]: i["grams"] for i in quote["buy_fresh"]} == {"Banana": 100, "Whole Milk": 200}
    assert quote["amount"] == 450
    assert quote["delivery_estimate"].endswith("12:00–20:00")


def test_ordering_is_coming_soon_until_switched_on(db, kiini, daraja, monkeypatch):
    monkeypatch.delenv("BLEND_ORDERS_ENABLED")
    code, body = body_of(orders.quote(db, BlendOrderQuoteRequest(blend_food_id=kiini.id, slot="post"), USER))
    assert code == 403
    assert body["payload"] == {"coming_soon": True}
    code, body = place(db, kiini)
    assert code == 403
    assert daraja.pushes == []
    assert db.query(BlendOrderModel).count() == 0


def test_admins_can_order_before_launch(db, kiini, daraja, monkeypatch):
    monkeypatch.delenv("BLEND_ORDERS_ENABLED")
    code, _ = body_of(orders.quote(db, BlendOrderQuoteRequest(blend_food_id=kiini.id, slot="post"), ADMIN))
    assert code == 200


def test_a_blend_without_a_price_cannot_be_ordered(db, kiini, daraja):
    kiini.kit_price = None
    db.commit()
    code, body = place(db, kiini)
    assert code == 409
    assert daraja.pushes == []
    assert db.query(BlendOrderModel).count() == 0


def test_paid_order_is_confirmed_and_scheduled_without_granting_a_tier(db, kiini, daraja):
    code, body = place(db, kiini)
    assert code == 200
    order = body["payload"]
    assert order["status"] == "awaiting_payment"
    assert order["contact_phone"] == "254712345678"
    assert daraja.pushes[0]["amount"] == 450
    assert daraja.pushes[0]["description"] == "Kiini"

    payment = db.query(PaymentHistoryModel).one()
    assert payment.membership_id is None and payment.blend_order_id == order["order_id"]

    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=450, receipt="SKT1"), db)

    code, body = get(db, order["order_id"])
    order = body["payload"]
    assert order["status"] == "confirmed"
    assert order["payment"]["receipt"] == "SKT1"
    assert order["delivery_window_start"].endswith("T12:00:00+03:00")
    assert order["delivery_window_end"].endswith("T20:00:00+03:00")
    assert db.query(SubscriptionModel).count() == 0
    BlendOrderRead.model_validate(order)
    PaymentRead.model_validate(db.query(PaymentHistoryModel).one())


def test_cancelled_prompt_fails_the_order(db, kiini, daraja):
    _, body = place(db, kiini)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", code=1032), db)
    _, body = get(db, body["payload"]["order_id"])
    assert body["payload"]["status"] == "payment_failed"
    assert body["payload"]["delivery_window_start"] is None


def test_underpayment_fails_the_order(db, kiini, daraja):
    _, body = place(db, kiini)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=45), db)
    assert db.get(BlendOrderModel, body["payload"]["order_id"]).status == BlendOrderStatus.PAYMENT_FAILED


def test_failed_push_fails_the_order(db, kiini, daraja):
    daraja.push_error = MpesaError("Invalid number")
    code, _ = place(db, kiini)
    assert code == 502
    assert db.query(BlendOrderModel).one().status == BlendOrderStatus.PAYMENT_FAILED


def test_late_callback_is_covered_by_polling(db, kiini, daraja):
    _, body = place(db, kiini)
    payment = db.query(PaymentHistoryModel).one()
    payment.created_at -= timedelta(minutes=1)
    db.commit()
    daraja.query_result = mpesa_client.StkQueryResult(result_code=0, result_desc="ok")

    _, body = get(db, body["payload"]["order_id"])
    assert body["payload"]["status"] == "confirmed"
    assert body["payload"]["payment"]["payment_status"] == PaymentStatus.COMPLETED.value


def test_one_prompt_at_a_time(db, kiini, daraja):
    place(db, kiini)
    code, _ = place(db, kiini)
    assert code == 409
    assert len(daraja.pushes) == 1


def test_someone_elses_order_is_not_found(db, kiini, daraja):
    _, body = place(db, kiini)
    code, _ = get(db, body["payload"]["order_id"], user=OTHER)
    assert code == 404


def test_bad_contact_phone_is_refused_before_anything_is_written(db, kiini, daraja):
    code, _ = place(db, kiini, contact_phone="12345")
    assert code == 400
    assert db.query(BlendOrderModel).count() == 0


def _paid_order(db, kiini, daraja, paid_at, n):
    place(db, kiini)
    payment = db.query(PaymentHistoryModel).filter_by(provider_request_id=f"ws_CO_{n}").one()
    confirm_order(db, payment, receipt=f"R{n}", now=paid_at)
    db.commit()
    return payment.blend_order_id


def test_admin_queue_runs_in_delivery_order(db, kiini, daraja):
    afternoon = _paid_order(db, kiini, daraja, utc(2026, 10, 5, 10), 1)  # 13:00 local → tomorrow
    morning = _paid_order(db, kiini, daraja, utc(2026, 10, 5, 6), 2)     # 09:00 local → today
    _, body = body_of(orders.admin_queue(db, ADMIN))
    assert [o["order_id"] for o in body["payload"]] == [morning, afternoon]


def test_admin_walks_an_order_through_delivery(db, kiini, daraja):
    order_id = _paid_order(db, kiini, daraja, utc(2026, 10, 5, 6), 1)

    def move(to):
        return body_of(orders.admin_update_status(
            db, AdminBlendOrderStatusRequest(order_id=order_id, status=to), ADMIN))

    assert move(BlendOrderStatus.DELIVERED)[0] == 409  # not dispatched yet
    assert move(BlendOrderStatus.OUT_FOR_DELIVERY)[0] == 200
    code, body = move(BlendOrderStatus.DELIVERED)
    assert code == 200 and body["payload"]["delivered_at"]
    assert move(BlendOrderStatus.CANCELLED)[0] == 409  # already delivered
    _, body = body_of(orders.admin_queue(db, ADMIN))
    assert body["payload"] == []


def test_unpaid_orders_cannot_be_moved_by_hand(db, kiini, daraja):
    _, body = place(db, kiini)
    code, _ = body_of(orders.admin_update_status(db, AdminBlendOrderStatusRequest(
        order_id=body["payload"]["order_id"], status=BlendOrderStatus.OUT_FOR_DELIVERY), ADMIN))
    assert code == 409


def test_price_change_does_not_touch_placed_orders(db, kiini, daraja):
    _, body = place(db, kiini)
    body_of(orders.admin_set_price(db, AdminSetKitPriceRequest(blend_food_id=kiini.id, kit_price=500), ADMIN))
    assert float(db.get(BlendOrderModel, body["payload"]["order_id"]).amount) == 450
    assert float(db.get(FoodModel, kiini.id).kit_price) == 500


def test_the_kit_is_dosed_for_the_athlete_not_the_reference(db, kiini, daraja):
    db.add(UserMetricsModel(
        user_id=USER["user_id"], gender="male", age=28, weight_kg=105, height_cm=185,
        body_fat_percentage=15, activity_level="active", is_current=True,
    ))
    db.commit()

    _, body = place(db, kiini)
    order = body["payload"]
    assert order["scale"] == 1.5
    assert {i["name"]: i["grams"] for i in order["buy_fresh"]} == {"Banana": 150, "Whole Milk": 300}
    assert {i["name"]: i["grams"] for i in order["packed_items"]}["Rolled Oats"] == 52.5
    # 350 g at 1.5x no longer fits 500 ml, so it ships in the litre container.
    assert order["container_ml"] == 1000
    assert "Pour into your Utakula 1 litre container." in order["instructions"]


# ---------------------------------------------------------------------------
# Sundays and public holidays
# ---------------------------------------------------------------------------


def local(y, m, d, hh, mm=0):
    """A Nairobi wall-clock time, as the naive UTC the code stores."""
    return datetime(y, m, d, hh, mm) - timedelta(hours=3)


def test_statutory_calendar():
    days = statutory_holidays(2026)
    assert days[date(2026, 4, 3)] == "Good Friday"
    assert days[date(2026, 4, 6)] == "Easter Monday"
    assert days[date(2026, 10, 10)] == "Mazingira Day"
    # 26 Dec 2027 is a Sunday: observed on the Monday.
    assert statutory_holidays(2027)[date(2027, 12, 27)] == "Utamaduni Day (observed)"


@pytest.mark.parametrize("paid, day, reason", [
    # Saturday morning: same day, Saturdays deliver.
    (local(2026, 10, 17, 10), date(2026, 10, 17), None),
    # Saturday afternoon: Sunday is skipped.
    (local(2026, 10, 17, 13), date(2026, 10, 19), "No deliveries on Sunday 18 Oct."),
    # Paid on a Sunday morning: same day would be Sunday.
    (local(2026, 10, 18, 9), date(2026, 10, 19), "No deliveries on Sunday 18 Oct."),
    # Friday afternoon before Mazingira Day (Sat 10 Oct): two days skipped.
    (local(2026, 10, 9, 15), date(2026, 10, 12),
     "No deliveries on Mazingira Day 10 Oct or Sunday 11 Oct."),
    # Monday afternoon before Mashujaa Day (Tue 20 Oct).
    (local(2026, 10, 19, 12), date(2026, 10, 21), "No deliveries on Mashujaa Day 20 Oct."),
])
def test_no_deliveries_on_sundays_or_holidays(paid, day, reason):
    slot = delivery_slot(paid)
    assert slot.day == day
    assert slot.delay_reason == reason
    assert slot.delayed is (reason is not None)


def test_admin_holidays_close_a_day():
    idd = {date(2026, 10, 14): "Idd-ul-Fitr"}
    slot = delivery_slot(local(2026, 10, 13, 14), idd)
    assert slot.day == date(2026, 10, 15)
    assert slot.delay_reason == "No deliveries on Idd-ul-Fitr 14 Oct."


def test_confirmation_records_the_delay(db, kiini, daraja):
    place(db, kiini)
    payment = db.query(PaymentHistoryModel).one()
    order = confirm_order(db, payment, receipt="R1", now=local(2026, 10, 17, 13))
    db.commit()
    assert order.delivery_delay_reason == "No deliveries on Sunday 18 Oct."
    _, body = get(db, order.id)
    assert body["payload"]["delivery_delay_reason"] == "No deliveries on Sunday 18 Oct."
    assert "No deliveries on Sunday 18 Oct." in body["message"]


def test_adding_a_holiday_moves_orders_due_that_day_and_tells_the_customer(
    db, kiini, daraja, pushes, monkeypatch
):
    import controllers.blend_order_controller as module
    monkeypatch.setattr(module, "datetime", types.SimpleNamespace(utcnow=lambda: local(2026, 10, 12, 9)))
    # Paid Tue 13 Oct morning: due the same day.
    order_id = _paid_order(db, kiini, daraja, local(2026, 10, 13, 9), 1)
    pushes.clear()

    code, body = body_of(orders.admin_add_holiday(
        db, AdminHolidayRequest(holiday_date=date(2026, 10, 13), name="Idd-ul-Fitr"), ADMIN))
    assert code == 200 and body["payload"] == [order_id]

    order = db.get(BlendOrderModel, order_id)
    assert order.delivery_window_start == local(2026, 10, 14, 12)
    assert order.delivery_delay_reason == "No deliveries on Idd-ul-Fitr 13 Oct."
    assert len(pushes) == 1 and pushes[0][1] == "Delivery moved"

    # Statutory days and Sundays are already closed.
    code, _ = body_of(orders.admin_add_holiday(
        db, AdminHolidayRequest(holiday_date=date(2026, 10, 18), name="Anything"), ADMIN))
    assert code == 409


# ---------------------------------------------------------------------------
# Fulfilment notifications
# ---------------------------------------------------------------------------


def test_customer_is_told_once_when_payment_confirms(db, kiini, daraja, pushes):
    _, body = place(db, kiini)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=450), db)
    # Safaricom retries callbacks; the second must not push again.
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=450), db)

    assert len(pushes) == 1
    user_id, title, text = pushes[0]
    assert user_id == USER["user_id"] and title == "Kiini kit ordered"
    # And it waits in the inbox, pointing at the order.
    alert = db.query(AlertModel).one()
    assert (alert.alert_type, alert.title) == ("order_update", "Kiini kit ordered")
    assert alert.data["kind"] == "order_confirmed" and alert.data["order_id"]
    assert "Have ready:" in text and "100 g Banana" in text and "200 g Whole Milk" in text


def test_customer_is_told_when_payment_fails(db, kiini, daraja, pushes):
    place(db, kiini)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", code=1032), db)
    assert [p[1] for p in pushes] == ["Payment didn't go through"]
    assert "Request cancelled by user" in pushes[0][2]


def test_customer_hears_about_dispatch_delivery_and_cancellation(db, kiini, daraja, pushes):
    first = _paid_order(db, kiini, daraja, local(2026, 10, 13, 9), 1)
    second = _paid_order(db, kiini, daraja, local(2026, 10, 13, 9), 2)
    pushes.clear()

    def move(order_id, to, reason=None):
        orders.admin_update_status(
            db, AdminBlendOrderStatusRequest(order_id=order_id, status=to, reason=reason), ADMIN)

    move(first, BlendOrderStatus.OUT_FOR_DELIVERY)
    move(first, BlendOrderStatus.DELIVERED)
    move(second, BlendOrderStatus.CANCELLED, reason="Out of oats")

    assert [p[1] for p in pushes] == [
        "Your Kiini kit is on its way", "Kiini kit delivered", "Order cancelled",
    ]
    assert "Have ready" in pushes[0][2]
    assert "Out of oats" in pushes[2][2] and "KES 450" in pushes[2][2]


def test_a_failed_push_does_not_fail_the_payment(db, kiini, daraja, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("FCM down")
    import firebase_admin.messaging as messaging
    monkeypatch.undo()  # drop the recording stub; use the real sender
    monkeypatch.setenv("BLEND_ORDERS_ENABLED", "true")
    monkeypatch.setattr(messaging, "send", boom)
    monkeypatch.setattr(mpesa_client, "stk_push", daraja.stk_push)
    monkeypatch.setattr(mpesa_client, "load_config", lambda: types.SimpleNamespace(callback_token=TOKEN))
    db.add(UserModel(id=USER["user_id"], username="a", email="a@x.ke", device_token="tok"))
    db.commit()

    _, body = place(db, kiini)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=450), db)
    assert db.get(BlendOrderModel, body["payload"]["order_id"]).status == BlendOrderStatus.CONFIRMED
