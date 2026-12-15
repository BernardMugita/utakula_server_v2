"""The website's user dashboard: plan, goals and blends, for the caller only.

Runs the real controllers against an in-memory database with Daraja faked,
reusing the payment and blend-order fixtures.
"""

import asyncio
import types
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.account_controller import AccountController
from controllers.payment_controller import PaymentController
from models.alert_model import AlertModel
from models.athlete_profile_model import AthleteProfileModel
from models.blend_log_model import BlendLogModel
from models.blend_notification_log_model import BlendNotificationLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.delivery_holiday_model import DeliveryHolidayModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel
from models.membership_model import MembershipModel
from models.models import Base
from models.pantry_item_model import PantryItemModel
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from schemas.account_schema import CancelRequest, GoalsUpdate, RenewRequest
from tests.test_blend_orders import _food, daraja, ordering_open, pushes  # noqa: F401  fixtures
from tests.test_payments import TOKEN, callback
from utils.enums import BillingCycle, BlendOrderStatus, MembershipType, SubscriptionStatus

USER = {"user_id": "11111111-1111-4111-8111-111111111111"}
OTHER = {"user_id": "22222222-2222-4222-8222-222222222222"}

account = AccountController()
payments = PaymentController()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        FoodModel.__table__, CalorieModel.__table__, FoodIngredientModel.__table__,
        PantryItemModel.__table__, UserMetricsModel.__table__, AthleteProfileModel.__table__,
        BlendOrderModel.__table__, PaymentHistoryModel.__table__, BlendLogModel.__table__,
        DeliveryHolidayModel.__table__, BlendNotificationLogModel.__table__, AlertModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id=USER["user_id"], username="ann", email="ann@x.ke"),
        UserModel(id=OTHER["user_id"], username="ben", email="ben@x.ke"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def plans(db):
    plus = MembershipModel(
        membership_type=MembershipType.PLUS, membership_name="Utakula Plus",
        membership_price=600, billing_cycle=BillingCycle.MONTHLY,
        features={"pantry": True, "shopping_list": True, "shared_meal_plans": True, "max_shared_users": 1},
    )
    elite = MembershipModel(
        membership_type=MembershipType.ELITE, membership_name="Utakula Elite",
        membership_price=800, billing_cycle=BillingCycle.MONTHLY,
        features={"pantry": True, "shopping_list": True, "athlete_zero": True,
                  "preparation_instructions": True, "shared_meal_plans": True,
                  "max_shared_users": 6, "family_meal_plans": True},
    )
    db.add_all([plus, elite])
    db.commit()
    return types.SimpleNamespace(plus=plus, elite=elite)


def subscribe(db, membership, user=USER, days=20, status=SubscriptionStatus.ACTIVE):
    now = datetime.utcnow()
    db.add(SubscriptionModel(
        user_id=user["user_id"], membership_id=membership.id, subscription_status=status,
        currency="KES", subscription_start_date=now - timedelta(days=10),
        subscription_end_date=now + timedelta(days=days), auto_renew=True,
        trial_used=False, grace_periods_used=0,
    ))
    db.commit()


def metrics(db, user=USER, weight=80.0, when=None):
    db.add(UserMetricsModel(
        user_id=user["user_id"], gender="female", age=30, weight_kg=weight, height_cm=170,
        body_fat_percentage=25, activity_level="moderately_active", calculated_tdee=2400,
        is_current=True, created_at=when or datetime.utcnow(),
    ))
    db.commit()


def athlete(db, user=USER, goal="WEIGHT_LOSS"):
    db.add(AthleteProfileModel(user_id=user["user_id"], body_goal=goal, sessions_per_week=4,
                               training_focus="strength", training_days=["mon", "thu"]))
    db.commit()


# ── Subscription ──

def test_free_user_sees_locked_features_and_plans(db, plans):
    view = account.subscription(db, USER)
    assert (view.tier, view.is_active, view.can_cancel) == ("free", False, False)
    assert {f.key: f.access for f in view.features}["pantry"] == "none"
    assert {f.key: f.required_tier for f in view.features}["athlete_zero"] == "elite"
    assert [p.name for p in view.plans] == ["Utakula Plus", "Utakula Elite"]  # cheapest first
    assert view.payments == []


def test_active_plan_shows_dates_and_unlocks(db, plans):
    subscribe(db, plans.plus)
    view = account.subscription(db, USER)
    assert (view.tier, view.plan_name, view.price, view.billing_cycle) == ("plus", "Utakula Plus", 600, "monthly")
    assert view.is_active and view.can_cancel and view.auto_renew
    assert 19 <= view.days_remaining <= 20
    access = {f.key: f.access for f in view.features}
    assert access["pantry"] == "full" and access["athlete_zero"] == "none"


def test_cancel_stops_renewal_and_keeps_the_plan(db, plans):
    subscribe(db, plans.plus)
    view = account.cancel(CancelRequest(reason="Travelling"), db, USER)
    assert view.status == "cancelled" and not view.auto_renew and view.is_active
    assert not view.can_cancel


def test_cancel_without_a_plan_is_a_clear_error(db, plans):
    with pytest.raises(HTTPException) as err:
        account.cancel(CancelRequest(), db, USER)
    assert err.value.status_code == 404
    assert "plan to cancel" in err.value.detail


def test_renew_pays_with_mpesa_and_reports_progress(db, plans, daraja):
    progress = asyncio.run(account.renew(
        RenewRequest(membership_id=plans.elite.id, phone_number="0712 345 678"), db, USER
    ))
    assert progress.payment_status == "pending"
    assert daraja.pushes[0]["amount"] == 800

    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=800, receipt="SKR1"), db)
    done = asyncio.run(account.payment(progress.payment_id, db, USER))
    assert (done.payment_status, done.receipt) == ("completed", "SKR1")
    assert done.ends_at is not None

    view = account.subscription(db, USER)
    assert view.tier == "elite"
    assert [(p.description, p.kind, p.status) for p in view.payments] == [
        ("Utakula Elite · monthly", "subscription", "completed")
    ]


def test_renew_errors_come_back_as_messages(db, plans, daraja):
    with pytest.raises(HTTPException) as err:
        asyncio.run(account.renew(
            RenewRequest(membership_id="00000000-0000-4000-8000-000000000000", phone_number="0712345678"),
            db, USER,
        ))
    assert err.value.status_code == 404 and err.value.detail == "That plan is not available."


def test_someone_elses_payment_is_not_found(db, plans, daraja):
    progress = asyncio.run(account.renew(
        RenewRequest(membership_id=plans.plus.id, phone_number="0712 345 678"), db, USER
    ))
    for payment_id in (progress.payment_id, "not-a-uuid"):
        with pytest.raises(HTTPException) as err:
            asyncio.run(account.payment(payment_id, db, OTHER))
        assert err.value.status_code == 404


# ── Goals ──

def test_goals_without_metrics(db):
    view = account.goals(db, USER)
    assert view.metrics is None and view.daily_target is None and not view.can_set_goal
    assert view.weight_history == []


def test_goals_show_target_and_weight_trend(db):
    metrics(db, weight=82, when=datetime.utcnow() - timedelta(days=30))
    old = db.query(UserMetricsModel).one()
    old.is_current = False
    db.commit()
    metrics(db, weight=80)
    athlete(db, goal="WEIGHT_LOSS")

    view = account.goals(db, USER)
    assert view.metrics.weight_kg == 80
    assert view.body_goal == "WEIGHT_LOSS" and view.can_set_goal
    assert view.daily_target == 1900  # 2400 TDEE less the 500 deficit
    assert [p.weight_kg for p in view.weight_history] == [82, 80]
    assert view.training.sessions_per_week == 4 and view.training.training_days == ["mon", "thu"]


def test_updating_weight_adds_to_the_history(db):
    metrics(db, weight=80, when=datetime.utcnow() - timedelta(days=7))
    view = account.update_goals(GoalsUpdate(weight_kg=78.5), db, USER)
    assert view.metrics.weight_kg == 78.5
    assert [p.weight_kg for p in view.weight_history] == [80, 78.5]
    rows = db.query(UserMetricsModel).filter_by(user_id=USER["user_id"]).all()
    assert sum(r.is_current for r in rows) == 1
    assert view.metrics.tdee != 2400  # recalculated for the new weight


def test_goal_needs_an_athlete_profile(db):
    metrics(db)
    with pytest.raises(HTTPException) as err:
        account.update_goals(GoalsUpdate(body_goal="MUSCLE_GAIN"), db, USER)
    assert err.value.status_code == 409
    athlete(db, goal="MAINTENANCE")
    view = account.update_goals(GoalsUpdate(body_goal="MUSCLE_GAIN"), db, USER)
    assert view.body_goal == "MUSCLE_GAIN" and view.daily_target == 2800


def test_weight_needs_metrics_first_and_nothing_half_saves(db):
    athlete(db, goal="MAINTENANCE")
    with pytest.raises(HTTPException) as err:
        account.update_goals(GoalsUpdate(weight_kg=70, body_goal="MUSCLE_GAIN"), db, USER)
    assert err.value.status_code == 409
    assert db.query(AthleteProfileModel).one().body_goal == "MAINTENANCE"


def test_empty_update_is_rejected(db):
    with pytest.raises(HTTPException) as err:
        account.update_goals(GoalsUpdate(), db, USER)
    assert err.value.status_code == 422


# ── Blends ──

def order(db, blend, status, user=USER, **extra):
    row = BlendOrderModel(
        user_id=user["user_id"], blend_food_id=blend.id, status=status, blend_name=blend.name,
        slot="post", scale=1.0, kcal=500, macros={}, packed_items=[], buy_fresh=[],
        instructions=[], warnings=[], container_ml=500, amount=450, currency="KES",
        delivery_address="Riverside", contact_phone="254712345678", **extra,
    )
    db.add(row)
    db.commit()
    return row


def test_blends_summary(db):
    blend = _food(db, "Kiini", 500, 25, role="blend", price=450, portion=350)
    athlete(db)
    now = datetime.utcnow()
    for days_ago in (1, 2, 40):
        db.add(BlendLogModel(user_id=USER["user_id"], blend_food_id=blend.id, slot="post", scale=1.0,
                             consumed_at=now - timedelta(days=days_ago), kcal=500, protein_g=25,
                             carbs_g=60, fat_g=8, fiber_g=4))
    db.commit()
    order(db, blend, BlendOrderStatus.DELIVERED)
    soon = order(db, blend, BlendOrderStatus.CONFIRMED, delivery_window_start=now + timedelta(days=1))
    order(db, blend, BlendOrderStatus.CONFIRMED, user=OTHER)

    view = account.blends(db, USER)
    assert view.has_athlete_profile and view.streak is not None
    assert (view.last_30_days.kits, view.last_30_days.kcal, view.last_30_days.protein_g) == (2, 1000, 50)
    assert len(view.weeks) == 8 and sum(w.kits for w in view.weeks) >= 2
    assert [l.blend_name for l in view.recent_logs] == ["Kiini"] * 3
    assert len(view.orders) == 2  # only the caller's
    assert view.next_delivery["order_id"] == soon.id
    assert view.next_delivery["blend_food_id"] == blend.id  # for reordering


def test_blends_for_someone_new(db):
    view = account.blends(db, USER)
    assert not view.has_athlete_profile and view.streak is None
    assert view.last_30_days.kits == 0 and view.orders == [] and view.next_delivery is None
