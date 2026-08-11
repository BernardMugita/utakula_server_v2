from typing import List, Optional, Union
import uuid
from pydantic import BaseModel

from schemas.calorie_schema import CalorieRead, FoodRead

# FoodRead is re-exported, not redefined. A second copy used to live here and
# the two drifted: the generator is written against the one in calorie_schema,
# which carries `role`, while the API served this one, which did not. Pydantic
# ignores unknown keyword arguments, so `new_meal_plan_controller` passing
# `role=food.role` was dropped in silence and the planner fell back to guessing
# roles from macro_nutrient — the exact guesswork the column was added to end.
# Every test imported the other copy and passed throughout.
#
# One class now, so a field added for one caller cannot go missing for the
# other. It belongs in a food module rather than a calorie one; moving it is a
# wide rename best done on its own.
__all__ = ["FoodRead"]


class FoodCreate(BaseModel):
    image_url: str
    name: str
    macro_nutrient: str
    meal_type: str
    reference_portion_grams: int
    dietary_tags: List[str] = []
    allergens: List[str] = []
    suitable_for_conditions: List[str] = []
    calories: CalorieRead

class CreateFoodResponse(BaseModel):
    status: str
    message: str
    payload: Union[List[FoodRead], FoodRead, str, List]
    
class CreateBulkFoodResponse(BaseModel):
    status: str
    message: str
    payload: List[FoodRead] | str

class FoodUpdate(BaseModel):
    id: uuid.UUID
    image_url: str
    name: str
    macro_nutrient: str
    meal_type: str

class FoodGet(BaseModel):
    id: uuid.UUID    
    
class FoodDelete(BaseModel):
    id: uuid.UUID
    
class RetrieveFoodResponse(BaseModel):
    status: str
    message: str
    payload: FoodRead | list[FoodRead] | str
    
class UpdateFoodResponse(BaseModel):
    status: str
    message: str
    payload: FoodRead | str
    
class DeleteFoodResponse(BaseModel):
    status: str
    payload: str
    
    class Config:
        from_attributes = True