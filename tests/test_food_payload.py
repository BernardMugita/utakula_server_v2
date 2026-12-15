"""What the food payload carries, and that it keeps carrying it.

Pydantic ignores keyword arguments it does not recognise, so a field the schema
has not declared is dropped in silence. That has now cost this project four
fields — dietary_tags, allergens, suitable_for_conditions and role — each time
looking like working software: the caller passes the value, the response omits
it, nothing raises.

These tests assert on what comes out the far end rather than on what the model
declares, because declaring it was never the half that failed.
"""

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, selectinload

import models  # noqa: F401  — registers the mappers
from controllers.helpers.food_ingredients import (
    IngredientCycleError,
    depth_of,
    link_ingredient,
    would_create_cycle,
)
from models.calorie_model import CalorieModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel, MealTypeEnum
from models.models import Base
from schemas.calorie_schema import FoodRead as GeneratorFoodRead
from schemas.food_schema import FoodRead


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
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


def food(db, name, *, role=None, plannable=True, reference=100) -> FoodModel:
    row = FoodModel(
        id=str(uuid.uuid4()),
        name=name,
        image_url=f"{name}.png",
        macro_nutrient="carbohydrate",
        meal_type=MealTypeEnum.SUPPER_OR_LUNCH,
        reference_portion_grams=reference,
        role=role,
        is_plannable=plannable,
    )
    db.add(row)
    db.commit()
    return row


def served(db, row: FoodModel) -> FoodRead:
    """A food as the endpoint would serve it."""
    fresh = (
        db.query(FoodModel)
        .options(selectinload(FoodModel.ingredients))
        .filter(FoodModel.id == row.id)
        .one()
    )
    return FoodRead.model_validate(fresh)


# ── one schema, not two ───────────────────────────────────────────────────────

def test_the_api_and_the_generator_read_the_same_class():
    """They were separate, and drifted: only one had `role`, so the value the
    planner was handed went nowhere and it went back to guessing from
    macro_nutrient."""
    assert FoodRead is GeneratorFoodRead


@pytest.mark.parametrize(
    "field",
    ["role", "is_plannable", "ingredients", "reference_portion_grams",
     "dietary_tags", "allergens", "suitable_for_conditions"],
)
def test_the_payload_declares_every_field_a_caller_relies_on(field):
    assert field in FoodRead.model_fields


# ── the fields survive the round trip ─────────────────────────────────────────

def test_role_reaches_the_far_end(db):
    """The column exists so a leafy green is not filed as a protein. It only
    does that work if it arrives."""
    kale = food(db, "Kale", role="vegetable")

    assert served(db, kale).role == "vegetable"
    assert served(db, kale).model_dump()["role"] == "vegetable"


def test_a_food_with_no_role_says_so_rather_than_inventing_one(db):
    assert served(db, food(db, "Ugali")).role is None


def test_plannability_reaches_the_far_end(db):
    flour = food(db, "Wheat Flour", plannable=False)

    assert served(db, flour).is_plannable is False
    assert served(db, food(db, "Ugali")).is_plannable is True


def test_ingredients_reach_the_far_end(db):
    ugali = food(db, "Ugali")
    flour = food(db, "Maize Flour")
    link_ingredient(db, ugali.id, flour.id, 25.0)
    db.commit()

    payload = served(db, ugali)

    assert len(payload.ingredients) == 1
    assert str(payload.ingredients[0].ingredient_id) == flour.id
    assert payload.ingredients[0].grams_per_reference == 25.0
    assert payload.ingredients[0].optional is False


def test_a_base_food_carries_an_empty_list_not_a_missing_one(db):
    """Having no ingredients is the answer, not the absence of one — it is what
    makes a food something you buy."""
    payload = served(db, food(db, "Wheat Flour"))

    assert payload.ingredients == []
    assert "ingredients" in payload.model_dump()


def test_optional_ingredients_are_marked_in_the_payload(db):
    """The client cannot put oil in a 'you probably have this' group unless the
    server says which ones those are."""
    mandazi = food(db, "Mandazi")
    oil = food(db, "Cooking Oil")
    link_ingredient(db, mandazi.id, oil.id, 5.0, optional=True)
    db.commit()

    assert served(db, mandazi).ingredients[0].optional is True


def test_the_serialised_key_is_still_food_id(db):
    """Reading straight off the model needed an alias, since the attribute is
    `id`. Clients must not see that."""
    dump = served(db, food(db, "Ugali")).model_dump()

    assert "food_id" in dump
    assert "id" not in dump


# ── the guards on authoring ───────────────────────────────────────────────────

def test_a_food_cannot_be_given_itself_as_an_ingredient(db):
    ugali = food(db, "Ugali")

    with pytest.raises(IngredientCycleError):
        link_ingredient(db, ugali.id, ugali.id, 10.0)


def test_a_longer_loop_is_refused_too(db):
    """Beyond what the database CHECK can see. Expansion recurses, so this is a
    request that never returns rather than a number that is merely wrong."""
    pilau = food(db, "Pilau")
    cooked = food(db, "Rice (Cooked)")
    dry = food(db, "Rice (Dry)")
    link_ingredient(db, pilau.id, cooked.id, 60.0)
    link_ingredient(db, cooked.id, dry.id, 35.0)
    db.commit()

    with pytest.raises(IngredientCycleError):
        link_ingredient(db, dry.id, pilau.id, 1.0)


def test_a_legitimate_shared_ingredient_is_not_mistaken_for_a_loop(db):
    """Two dishes using flour is a diamond, not a cycle. Refusing it would make
    the whole model useless."""
    mandazi = food(db, "Mandazi")
    mahamri = food(db, "Mahamri")
    flour = food(db, "Wheat Flour")
    link_ingredient(db, mandazi.id, flour.id, 40.0)
    db.commit()

    assert would_create_cycle(db, mahamri.id, flour.id) is False
    link_ingredient(db, mahamri.id, flour.id, 35.0)
    db.commit()

    assert len(served(db, mahamri).ingredients) == 1


@pytest.mark.parametrize("grams", [0, -1, -0.5])
def test_an_ingredient_needs_a_real_quantity(db, grams):
    """Zero grams of maize is not a recipe, and it would divide into a shopping
    list as a line saying to buy nothing."""
    githeri = food(db, "Githeri")
    maize = food(db, "Dry Maize")

    with pytest.raises(ValueError):
        link_ingredient(db, githeri.id, maize.id, grams)


# ── depth ─────────────────────────────────────────────────────────────────────

def test_a_base_food_has_no_depth(db):
    assert depth_of(db, food(db, "Wheat Flour").id) == 0


def test_depth_counts_the_chain(db):
    """The two-level case the model exists to allow: pilau names cooked rice,
    which names dry rice."""
    pilau = food(db, "Pilau")
    cooked = food(db, "Rice (Cooked)")
    dry = food(db, "Rice (Dry)")
    link_ingredient(db, pilau.id, cooked.id, 60.0)
    link_ingredient(db, cooked.id, dry.id, 35.0)
    db.commit()

    assert depth_of(db, pilau.id) == 2
    assert depth_of(db, cooked.id) == 1
    assert depth_of(db, dry.id) == 0


def test_depth_is_the_longest_branch(db):
    """A dish is only as deep as its deepest ingredient, which is what the
    expansion will have to walk."""
    pilau = food(db, "Pilau")
    cooked = food(db, "Rice (Cooked)")
    dry = food(db, "Rice (Dry)")
    onion = food(db, "Onion")
    link_ingredient(db, pilau.id, cooked.id, 60.0)
    link_ingredient(db, pilau.id, onion.id, 20.0)
    link_ingredient(db, cooked.id, dry.id, 35.0)
    db.commit()

    assert depth_of(db, pilau.id) == 2
