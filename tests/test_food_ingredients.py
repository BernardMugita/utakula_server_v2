import uuid

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from models.calorie_model import CalorieModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.models import Base


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    # SQLite ignores foreign keys unless asked. Without this the RESTRICT rules
    # below would silently pass on a database that does not enforce them, which
    # is worse than not testing them at all.
    @event.listens_for(engine, "connect")
    def _fk_on(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(
        bind=engine,
        tables=[
            FoodModel.__table__,
            CalorieModel.__table__,
            FoodIngredientModel.__table__,
        ],
    )
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def food(db, name, *, reference=100, plannable=None) -> FoodModel:
    row = FoodModel(
        id=str(uuid.uuid4()),
        name=name,
        macro_nutrient="carbohydrate",
        meal_type=MealTypeEnum.SUPPER_OR_LUNCH,
        reference_portion_grams=reference,
        **({} if plannable is None else {"is_plannable": plannable}),
    )
    db.add(row)
    db.commit()
    return row


def edge(db, parent, ingredient, grams=50.0, optional=False):
    row = FoodIngredientModel(
        food_id=parent.id,
        ingredient_id=ingredient.id,
        grams_per_reference=grams,
        optional=optional,
    )
    db.add(row)
    db.commit()
    return row


# ── what makes a food base ─────────────────────────────────────────────────────

def test_a_food_with_no_edges_is_base(db):
    """There is no flag for this, and there should not be: a base food is one
    nothing else could expand it into, which is exactly having no edges."""
    flour = food(db, "Wheat Flour")

    assert flour.ingredients == []


def test_a_derived_food_names_what_it_is_made_of(db):
    ugali = food(db, "Ugali")
    flour = food(db, "Maize Flour")
    edge(db, ugali, flour, grams=25.0)

    db.refresh(ugali)

    assert [i.ingredient_id for i in ugali.ingredients] == [flour.id]
    assert ugali.ingredients[0].grams_per_reference == 25.0


def test_edges_may_point_at_another_derived_food(db):
    """The decision that keeps the data honest: pilau names cooked rice, which
    names dry rice, so one yield ratio serves every dish containing rice."""
    pilau = food(db, "Pilau")
    cooked = food(db, "Rice (Cooked)")
    dry = food(db, "Rice (Dry)")

    edge(db, pilau, cooked, grams=60.0)
    edge(db, cooked, dry, grams=35.0)

    db.refresh(pilau)
    db.refresh(cooked)

    assert [i.ingredient_id for i in pilau.ingredients] == [cooked.id]
    assert [i.ingredient_id for i in cooked.ingredients] == [dry.id]
    assert dry.ingredients == []


# ── the guards ────────────────────────────────────────────────────────────────

def test_a_food_cannot_be_made_of_itself(db):
    """Expansion recurses, so this is a hung request rather than a wrong
    number. The database refuses it outright."""
    ugali = food(db, "Ugali")

    with pytest.raises(IntegrityError):
        edge(db, ugali, ugali)


def test_the_same_ingredient_cannot_be_listed_twice(db):
    """Needing more of something is a larger quantity, not a second row for the
    expansion to quietly sum."""
    mandazi = food(db, "Mandazi")
    flour = food(db, "Wheat Flour")
    edge(db, mandazi, flour, grams=40.0)

    with pytest.raises(IntegrityError):
        edge(db, mandazi, flour, grams=10.0)


def test_an_ingredient_in_use_cannot_be_deleted(db):
    """RESTRICT rather than CASCADE: dropping the edge would leave the dish
    shopping as itself, which looks exactly like working software."""
    githeri = food(db, "Githeri")
    beans = food(db, "Dry Beans")
    edge(db, githeri, beans)

    db.delete(beans)
    with pytest.raises(IntegrityError):
        db.commit()


def test_removing_a_dish_takes_its_recipe_with_it(db):
    """The edges are the dish's definition, so they have no meaning without it.
    Deleting the parent is the one direction that should clean up."""
    githeri = food(db, "Githeri")
    beans = food(db, "Dry Beans")
    edge(db, githeri, beans)

    db.delete(githeri)
    db.commit()

    assert db.query(FoodIngredientModel).count() == 0
    assert db.query(FoodModel).filter_by(id=beans.id).count() == 1


# ── planning ──────────────────────────────────────────────────────────────────

def test_foods_are_plannable_unless_said_otherwise(db):
    """Every food that existed before this column keeps competing for a slot
    exactly as it did — the migration adds a column, not a behaviour change."""
    assert food(db, "Ugali").is_plannable is True


def test_a_base_ingredient_can_be_marked_unplannable(db):
    """Shoppable and storable, but nobody should be served 300 g of flour."""
    assert food(db, "Wheat Flour", plannable=False).is_plannable is False


@pytest.mark.parametrize("optional", [True, False])
def test_optionality_is_a_property_of_the_pairing(db, optional):
    """Oil is incidental to mandazi and the entire point of a bottle of oil, so
    it is carried on the edge rather than on the ingredient."""
    mandazi = food(db, "Mandazi")
    oil = food(db, "Cooking Oil")

    row = edge(db, mandazi, oil, optional=optional)

    assert row.optional is optional


def test_optional_defaults_to_false(db):
    """An unmarked ingredient is something you have to buy. Defaulting the
    other way would quietly drop real items off the list."""
    samosa = food(db, "Samosa")
    flour = food(db, "Wheat Flour")

    db.add(
        FoodIngredientModel(
            food_id=samosa.id, ingredient_id=flour.id, grams_per_reference=30.0
        )
    )
    db.commit()

    assert db.query(FoodIngredientModel).one().optional is False
