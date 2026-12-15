"""One kitchen per shared plan: members cook from the owner's pantry."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers.athlete_controller import AthleteController
from controllers.helpers.pantry_scope import ensure_pantry_access, pantry_scope
from controllers.pantry_controller import PantryController
from models.calorie_model import CalorieModel
from models.food_model import FoodModel, MealTypeEnum
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.membership_model import MembershipModel
from models.models import Base
from models.notification_model import NotificationModel
from models.pantry_item_model import PantryItemModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.pantry_schema import (
    PantryAddRequest,
    PantryItemRemove,
    PantryItemUpsert,
    PantrySeedRequest,
)
from utils.enums import BillingCycle, MembershipType, ShareStatus, SubscriptionStatus

OWNER = {"user_id": "u-owner", "role": "user"}
PARTNER = {"user_id": "u-partner", "role": "user"}

controller = PantryController()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__,
        MealPlanModel.__table__, MealPlanShareModel.__table__, NotificationModel.__table__,
        FoodModel.__table__, CalorieModel.__table__, PantryItemModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add(UserModel(id=OWNER["user_id"], username="owner", email="owner@x.ke"))
    session.add(UserModel(id=PARTNER["user_id"], username="partner", email="partner@x.ke"))
    session.commit()
    try:
        yield session
    finally:
        session.close()


def plus(db, user_id=OWNER["user_id"], *, ends_in=timedelta(days=20), pantry=True):
    membership = MembershipModel(
        membership_type=MembershipType.PLUS, membership_name="Plus",
        membership_price=600, billing_cycle=BillingCycle.MONTHLY,
        features={"pantry": pantry, "shopping_list": True,
                  "shared_meal_plans": True, "max_shared_users": 1},
    )
    db.add(membership)
    db.flush()
    db.add(SubscriptionModel(
        user_id=user_id, membership_id=membership.id,
        subscription_status=SubscriptionStatus.ACTIVE,
        subscription_end_date=datetime.utcnow() + ends_in,
    ))
    db.commit()


def food(db, name):
    row = FoodModel(name=name, macro_nutrient="Carbohydrate",
                    meal_type=MealTypeEnum.SUPPER_OR_LUNCH, allergens=[])
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def shared(db):
    """The owner's Plus plan, shared with the partner, who follows it."""
    plus(db)
    plan = MealPlanModel(user_id=OWNER["user_id"], members=[PARTNER["user_id"]], meal_plan=[])
    db.add(plan)
    db.flush()
    db.add(MealPlanShareModel(
        meal_plan_id=plan.id, user_id=PARTNER["user_id"], invited_by=OWNER["user_id"],
        status=ShareStatus.ACCEPTED.value, role="viewer",
    ))
    db.get(UserModel, PARTNER["user_id"]).active_meal_plan_id = plan.id
    db.commit()
    return plan


def stock(db, user, food_id, grams):
    return controller.add_items(db, PantryAddRequest(items=[
        PantryItemUpsert(food_id=food_id, quantity_grams=grams),
    ]), user)


def holdings(db, user_id):
    return {
        item.food_id: item.quantity_grams
        for item in db.query(PantryItemModel).filter(PantryItemModel.user_id == user_id)
    }


def test_someone_on_their_own_plan_uses_their_own_pantry(db):
    rice = food(db, "Rice")
    response = stock(db, OWNER, rice.id, 500)

    assert response.shared_from is None
    assert holdings(db, OWNER["user_id"]) == {rice.id: 500}


def test_a_partner_following_the_plan_stocks_the_owners_pantry(db, shared):
    rice = food(db, "Rice")
    stock(db, OWNER, rice.id, 500)
    response = stock(db, PARTNER, rice.id, 250)

    assert response.shared_from == "owner"
    assert holdings(db, OWNER["user_id"]) == {rice.id: 750}
    assert holdings(db, PARTNER["user_id"]) == {}
    # Both of them read the same cupboard.
    assert [i.quantity_grams for i in controller.get_pantry(db, PARTNER).payload] == [750]
    assert controller.get_pantry(db, OWNER).shared_from is None


def test_a_partner_can_take_things_out_of_the_shared_pantry(db, shared):
    rice = food(db, "Rice")
    stock(db, OWNER, rice.id, 500)
    controller.remove_item(db, PantryItemRemove(food_id=rice.id), PARTNER)

    assert holdings(db, OWNER["user_id"]) == {}


def test_their_own_stock_waits_until_they_go_back_to_their_own_plan(db, shared):
    beans = food(db, "Beans")
    db.add(PantryItemModel(user_id=PARTNER["user_id"], food_id=beans.id, quantity_grams=300))
    db.commit()

    assert controller.get_pantry(db, PARTNER).payload == []

    db.get(UserModel, PARTNER["user_id"]).active_meal_plan_id = None
    db.commit()
    response = controller.get_pantry(db, PARTNER)
    assert response.shared_from is None
    assert [i.food_id for i in response.payload] == [beans.id]


def test_an_invite_not_yet_accepted_shares_nothing(db, shared):
    share = db.query(MealPlanShareModel).one()
    share.status = ShareStatus.PENDING.value
    db.commit()

    assert pantry_scope(db, PARTNER["user_id"]).holder_id == PARTNER["user_id"]


def test_while_sharing_is_paused_members_are_back_on_their_own_stock(db, shared):
    db.query(SubscriptionModel).one().subscription_end_date = datetime.utcnow() - timedelta(days=1)
    db.commit()

    scope = pantry_scope(db, PARTNER["user_id"])
    assert (scope.holder_id, scope.is_shared) == (PARTNER["user_id"], False)


def test_the_owner_pays_for_a_shared_pantry(db, shared):
    # The partner has no subscription of their own, and does not need one.
    scope = ensure_pantry_access(db, PARTNER["user_id"], write=True)
    assert scope.holder_id == OWNER["user_id"]

    db.get(UserModel, PARTNER["user_id"]).active_meal_plan_id = None
    db.commit()
    with pytest.raises(HTTPException) as refused:
        ensure_pantry_access(db, PARTNER["user_id"], write=False)
    assert refused.value.status_code == 402


def test_a_shared_plan_whose_owner_has_no_pantry_refuses_the_member(db, shared):
    db.query(MembershipModel).one().features = {
        "pantry": False, "shared_meal_plans": True, "max_shared_users": 1,
    }
    db.commit()

    with pytest.raises(HTTPException) as refused:
        ensure_pantry_access(db, PARTNER["user_id"], write=True)
    assert refused.value.status_code == 402


def test_seeding_works_on_the_shared_pantry(db, shared):
    rice = food(db, "Rice")
    stock(db, OWNER, rice.id, 500)

    # Already stocked, so seeding is skipped: the owner's pantry was checked,
    # not the partner's empty one.
    response = controller.seed_from_history(db, PantrySeedRequest(), PARTNER)
    assert response.status == "warning"
    assert response.shared_from == "owner"


def test_an_athletes_blend_reads_the_shared_kitchen(db, shared):
    oats = food(db, "Oats")
    stock(db, OWNER, oats.id, 400)

    assert AthleteController._pantry_grams(db, PARTNER["user_id"], [oats.id]) == {oats.id: 400}
