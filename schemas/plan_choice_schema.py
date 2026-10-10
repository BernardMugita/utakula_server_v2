from typing import Optional

from pydantic import BaseModel


class PlanChoiceRequest(BaseModel):
    # Null goes back to the default: the user's own plan for the active one,
    # the active plan for reminders.
    meal_plan_id: Optional[str] = None


class PlanChoice(BaseModel):
    """Where each choice resolves to now, not merely what was stored."""

    own_meal_plan_id: Optional[str] = None
    active_meal_plan_id: Optional[str] = None
    reminder_meal_plan_id: Optional[str] = None
    # Whether reminders were pointed somewhere explicitly, or follow the
    # active plan.
    reminders_follow_active: bool = True


class PlanChoiceResponse(BaseModel):
    status: str
    message: str
    payload: PlanChoice | str
