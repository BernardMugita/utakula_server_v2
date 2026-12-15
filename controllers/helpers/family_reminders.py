"""A family plan's reminder says how much of each food is the reader's."""

from typing import List

from sqlalchemy.orm import Session

from models.household_model import HouseholdMemberModel, HouseholdModel


def own_portions(db: Session, plan, user_id: str, foods: List[dict]) -> List[dict]:
    """``foods`` named with ``user_id``'s grams, on a family plan they are in.

    Anyone else, and any personal plan, gets the foods unchanged.
    """
    if getattr(plan, "plan_type", None) != "FAMILY" or not plan.household_id:
        return foods
    member = db.query(HouseholdMemberModel).join(HouseholdModel).filter(
        HouseholdModel.id == plan.household_id,
        HouseholdMemberModel.linked_user_id == str(user_id),
    ).first()
    if member is None:
        return foods

    named = []
    for food in foods:
        mine = next(
            (p for p in (food.get("member_portions") or []) if p.get("member_id") == member.id),
            None,
        )
        if mine and mine.get("swap"):
            # Their own dish at this sitting, not the family's.
            swap = mine["swap"]
            food = {**food, "name": f"{swap['grams']:g} g {swap['name']}"}
        elif mine:
            food = {**food, "name": f"{mine['grams']:g} g {food['name']}"}
        named.append(food)
    return named
