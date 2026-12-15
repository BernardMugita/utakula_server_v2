import uuid
from pydantic import AliasChoices, BaseModel, Field, field_validator
from typing import Optional

from schemas.food_ingredient_schema import IngredientRead

# Nutrient Breakdown Schema
class NutrientBreakdown(BaseModel):
    amount: float = Field(..., description="The amount of the nutrient.")
    calories: float = Field(..., description="Calories derived from the nutrient.")
    unit: str = Field(..., description="The unit for the nutrient amount, e.g., 'g'.")

class BreakdownSchema(BaseModel):
    carbohydrate: Optional[NutrientBreakdown] = None
    protein: Optional[NutrientBreakdown] = None
    fat: Optional[NutrientBreakdown] = None
    fiber: Optional[NutrientBreakdown] = None

# Calorie Data Schema
class CaloriesData(BaseModel):
    total: int
    breakdown: BreakdownSchema

# Food Creation Schema
class FoodWithCaloriesCreate(BaseModel):
    name: str
    image_url: str
    macro_nutrient: str
    meal_type: str
    dietary_tags: list[str] = []
    allergens: list[str] = []
    suitable_for_conditions: list[str] = []
    calories: CaloriesData 

class CalorieRead(BaseModel):
    calorie_id: str = Field(..., alias='id')
    food_id: str | None
    total: int
    breakdown: BreakdownSchema
    
    class Config:
        from_attributes = True
        populate_by_name = True

class FoodRead(BaseModel):
    # The column is `food_id` but the mapped attribute is `id`, so reading a
    # FoodModel directly has to accept either. The serialised key stays
    # `food_id` — clients see no change.
    food_id: uuid.UUID = Field(validation_alias=AliasChoices("food_id", "id"))
    image_url: str
    name: str
    macro_nutrient: str
    meal_type: str
    calories: Optional[CalorieRead] = None

    # All calorie figures are per this many grams, not per 100. Without it here,
    # every consumer fell back to assuming 100 and mis-sized portions for any
    # food referenced at another weight.
    reference_portion_grams: int = 100

    # The stored role, when one has been assigned. Without it here the generator
    # silently falls back to deriving a role from macro_nutrient — which cannot
    # tell a leafy green from a protein, so backfilling the column would have had
    # no effect whatsoever.
    role: Optional[str] = None

    # These three were absent while callers passed them anyway. Pydantic
    # defaults to extra="ignore", so they were silently dropped and the dietary
    # filter saw empty lists for every food.
    dietary_tags: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    suitable_for_conditions: list[str] = Field(default_factory=list)

    # Whether this food may be served as a meal. Base ingredients are shoppable
    # and storable, but nobody should be offered 300 g of wheat flour.
    is_plannable: bool = True

    # What the food is made of; empty for a base food. Empty is the meaningful
    # answer rather than a missing one — having no ingredients is precisely what
    # makes a food something you buy.
    ingredients: list[IngredientRead] = Field(default_factory=list)

    @field_validator("dietary_tags", "allergens", "suitable_for_conditions", mode="before")
    @classmethod
    def _null_list_to_empty(cls, value):
        """The underlying columns are nullable JSON, so NULL arrives as None."""
        return [] if value is None else value

    class Config:
        from_attributes = True
        populate_by_name = True

class CreateFoodResponse(BaseModel):
    status: str
    message: str
    payload: FoodRead | str

class CalorieCreate(BaseModel):
    food_id: str
    total: int
    breakdown: BreakdownSchema

class CreateCalorieResponse(BaseModel):
    status: str
    message: str
    payload: CalorieRead | str
    
class FetchCalorieResponse(BaseModel):
    status: str
    message: str
    payload: CalorieRead | list[CalorieRead] | str
    
class CalorieGet(BaseModel):
    food_id: str

class CalorieUpdate(BaseModel):
    id: uuid.UUID
    total: Optional[int] = None
    breakdown: Optional[BreakdownSchema] = None

class UpdateCalorieResponse(BaseModel):
    status: str
    message: str
    payload: CalorieRead | str