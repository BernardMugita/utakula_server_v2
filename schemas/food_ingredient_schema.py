import uuid

from pydantic import BaseModel, Field


class IngredientRead(BaseModel):
    """One edge of a food's composition.

    Carries the id rather than the whole ingredient. Every consumer already
    holds the full catalogue — the app fetches it on start, the generator loads
    it per request — so repeating a food's name, image and nutrition inside each
    of the dishes that use it would multiply the payload to say nothing new.
    """

    ingredient_id: uuid.UUID

    # Against the parent's reference_portion_grams, not against 100 g, so it
    # composes with the portion maths already in use: a G-gram serving of the
    # parent uses (G / parent.reference_portion_grams) of this.
    grams_per_reference: float

    # Salt, oil, spices — assumed already in the kitchen. Listed apart from the
    # shopping rather than dropped, since a kitchen can run out of oil.
    optional: bool = False

    class Config:
        from_attributes = True


class IngredientWrite(BaseModel):
    """An edge as authored, by name rather than by id.

    The seeding and backfill work is written by a person reading a recipe, and
    "Wheat Flour" is checkable by eye in a way a UUID is not.
    """

    ingredient_name: str
    grams_per_reference: float = Field(gt=0)
    optional: bool = False
