"""Elite family plans: the household, the people in it, and their week.

The household is the owner's: every lookup goes through the caller, so a
member id from someone else's household reads as not found. Changing who is
in it, or what they need, re-portions the owner's family plan at once.
"""

import logging
from datetime import date, datetime
from typing import Dict, Optional, Tuple

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from controllers.helpers.family_energy import (
    EnergyTarget,
    TargetUnavailable,
    daily_target,
    reference_kcal,
    with_portions,
)
from controllers.helpers.feedback_helpers import standings_for
from controllers.helpers.meal_plan_helpers import MealPlanHelpers
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.user_metrics_model import UserMetricsModel
from models.user_model import UserModel
from schemas.household_schema import (
    FamilyMemberTarget,
    FamilyPlanResponse,
    FamilyPlanSuggestion,
    HouseholdMemberRead,
    HouseholdRead,
    HouseholdResponse,
    HouseholdSave,
    MemberAdd,
    MemberRef,
    MemberUpdate,
)
from utils.enums import ShareStatus

logger = logging.getLogger(__name__)

# People, not accounts: a household of six account holders can still have
# small children who will never sign in.
HOUSEHOLD_MAX_MEMBERS = 10

FAMILY = "FAMILY"
PERSONAL = "PERSONAL"


# ── Targets ──────────────────────────────────────────────────────────────────

def member_target(db: Session, member: HouseholdMemberModel) -> EnergyTarget:
    """Raises TargetUnavailable with a reason the owner can act on."""
    profile = None
    if member.linked_user_id:
        profile = db.query(UserMetricsModel).filter(
            UserMetricsModel.user_id == member.linked_user_id,
            UserMetricsModel.is_current == True,  # noqa: E712
        ).first()
        if profile is None and not member.tdee:
            raise TargetUnavailable(
                f"{member.display_name} has not set up their profile yet, so their needs are unknown."
            )
    return daily_target(
        age=member.age,
        sex=member.sex,
        weight_kg=member.weight_kg,
        height_cm=member.height_cm,
        activity_level=member.activity_level or "sedentary",
        body_goal=member.body_goal or "MAINTENANCE",
        tdee=member.tdee,
        profile_tdee=profile.calculated_tdee if profile else None,
        profile_weight_kg=profile.weight_kg if profile else None,
    )


def household_targets(
    db: Session, household: HouseholdModel
) -> Tuple[Dict[str, EnergyTarget], Dict[str, str]]:
    targets, problems = {}, {}
    for member in household.members:
        try:
            targets[member.id] = member_target(db, member)
        except TargetUnavailable as reason:
            problems[member.id] = str(reason)
    return targets, problems


def owner_member(household: HouseholdModel) -> Optional[HouseholdMemberModel]:
    return next(
        (m for m in household.members if m.linked_user_id == household.owner_id), None
    )


def family_week(db: Session, plan: MealPlanModel, days: list) -> list:
    """``days`` with everyone's portions, for a family plan; unchanged otherwise.

    Anyone without a target yet is left out rather than failing the save:
    their portion appears once their details are complete.
    """
    if plan.plan_type != FAMILY or not plan.household_id or not plan.family_reference_kcal:
        return days
    household = db.get(HouseholdModel, plan.household_id)
    if household is None:
        return days
    targets, _ = household_targets(db, household)
    people = [
        (m.id, m.display_name, targets[m.id].kcal)
        for m in household.members if m.id in targets
    ]
    return with_portions(days, people, plan.family_reference_kcal)


def refresh_family_portions(db: Session, household: HouseholdModel) -> None:
    """Re-portion the owner's family plan after the household changed. Commits."""
    plan = db.query(MealPlanModel).filter(
        MealPlanModel.user_id == household.owner_id,
        MealPlanModel.household_id == household.id,
        MealPlanModel.plan_type == FAMILY,
    ).first()
    if plan is None:
        return
    # Imported here: the planner imports this module.
    from controllers.new_meal_plan_controller import MealPlanController

    planner = MealPlanController()
    plan.meal_plan = family_week(db, plan, plan.meal_plan or [])
    planner._wipe_normalized_tables(db, plan.id)
    db.flush()
    planner._populate_normalized_tables(db, plan.id, plan.meal_plan)
    db.commit()


# ── Views ────────────────────────────────────────────────────────────────────

def _member_view(db, household, member, targets, problems) -> HouseholdMemberRead:
    is_owner = member.linked_user_id == household.owner_id
    # Another adult's account: their profile is theirs to see, not the owner's.
    private = member.linked_user_id is not None and not is_owner
    target = targets.get(member.id)
    return HouseholdMemberRead(
        id=member.id,
        display_name=member.display_name,
        is_owner=is_owner,
        has_account=member.linked_user_id is not None,
        age=None if private else member.age,
        sex=None if private else member.sex,
        weight_kg=None if private else member.weight_kg,
        height_cm=None if private else member.height_cm,
        activity_level=member.activity_level,
        body_goal=member.body_goal,
        tdee=member.tdee,
        allergies=member.allergies or [],
        dietary_restrictions=member.dietary_restrictions or [],
        medical_conditions=member.medical_conditions or [],
        target_kcal=None if (private and target and target.source == "profile") else (target.kcal if target else None),
        target_source=target.source if target else None,
        problem=problems.get(member.id),
    )


def _household_view(db: Session, household: HouseholdModel) -> HouseholdRead:
    targets, problems = household_targets(db, household)
    plan = db.query(MealPlanModel).filter(MealPlanModel.user_id == household.owner_id).first()
    return HouseholdRead(
        id=household.id,
        name=household.name,
        members=[_member_view(db, household, m, targets, problems) for m in household.members],
        max_members=HOUSEHOLD_MAX_MEMBERS,
        has_family_plan=bool(plan and plan.plan_type == FAMILY and plan.household_id == household.id),
    )


def _error(code: int, message: str, response_type=HouseholdResponse):
    return JSONResponse(
        status_code=code,
        content=response_type(status="error", message=message, payload="").model_dump(),
    )


class HouseholdController:
    def _household(self, db: Session, owner_id: str) -> Optional[HouseholdModel]:
        return db.query(HouseholdModel).filter(HouseholdModel.owner_id == owner_id).first()

    def get(self, db: Session, current_user: dict):
        household = self._household(db, current_user["user_id"])
        if household is None:
            return HouseholdResponse(status="success", message="No household yet", payload=None)
        return HouseholdResponse(
            status="success", message="Household", payload=_household_view(db, household)
        )

    def save(self, db: Session, request: HouseholdSave, current_user: dict):
        """Create the household — with the owner in it — or rename it."""
        owner_id = current_user["user_id"]
        household = self._household(db, owner_id)
        if household is None:
            owner = db.get(UserModel, owner_id)
            household = HouseholdModel(owner_id=owner_id, name=request.name.strip())
            db.add(household)
            db.flush()
            db.add(HouseholdMemberModel(
                household_id=household.id,
                linked_user_id=owner_id,
                display_name=owner.username,
                allergies=[], dietary_restrictions=[], medical_conditions=[],
            ))
        else:
            household.name = request.name.strip()
        db.commit()
        db.refresh(household)
        return HouseholdResponse(
            status="success", message="Household saved", payload=_household_view(db, household)
        )

    def add_member(self, db: Session, request: MemberAdd, current_user: dict):
        owner_id = current_user["user_id"]
        household = self._household(db, owner_id)
        if household is None:
            return _error(status.HTTP_404_NOT_FOUND, "Set up your household first.")
        if len(household.members) >= HOUSEHOLD_MAX_MEMBERS:
            return _error(
                status.HTTP_409_CONFLICT,
                f"A household can have up to {HOUSEHOLD_MAX_MEMBERS} people.",
            )

        if request.linked_user_id:
            if not self._may_link(db, owner_id, request.linked_user_id):
                return _error(
                    status.HTTP_400_BAD_REQUEST,
                    "Only someone who has accepted an invite to your plan can be added by account.",
                )
            if any(m.linked_user_id == request.linked_user_id for m in household.members):
                return _error(status.HTTP_409_CONFLICT, "They are already in your household.")
        elif not request.consent:
            return _error(
                status.HTTP_400_BAD_REQUEST,
                "Confirm you have their permission (or are their parent or guardian) "
                "to enter their details.",
            )

        member = HouseholdMemberModel(
            household_id=household.id,
            linked_user_id=request.linked_user_id,
            display_name=request.display_name.strip(),
            consented_at=None if request.linked_user_id else datetime.utcnow(),
            allergies=[], dietary_restrictions=[], medical_conditions=[],
        )
        self._apply(member, request)

        # Refuse details that cannot produce a target now, rather than
        # discover it when the plan is generated. An account without a
        # profile is the exception: that is theirs to fix, not the owner's.
        if not request.linked_user_id:
            try:
                member_target(db, member)
            except TargetUnavailable as reason:
                return _error(status.HTTP_400_BAD_REQUEST, str(reason))

        db.add(member)
        db.commit()
        db.refresh(household)
        refresh_family_portions(db, household)
        return HouseholdResponse(
            status="success", message="Added", payload=_household_view(db, household)
        )

    def update_member(self, db: Session, request: MemberUpdate, current_user: dict):
        household = self._household(db, current_user["user_id"])
        member = self._member(household, request.member_id)
        if member is None:
            return _error(status.HTTP_404_NOT_FOUND, "That person is not in your household.")

        before = {k: getattr(member, k) for k in request.model_fields_set if hasattr(member, k)}
        self._apply(member, request)
        if member.linked_user_id is None:
            try:
                member_target(db, member)
            except TargetUnavailable as reason:
                for key, value in before.items():
                    setattr(member, key, value)
                return _error(status.HTTP_400_BAD_REQUEST, str(reason))

        db.commit()
        db.refresh(household)
        refresh_family_portions(db, household)
        return HouseholdResponse(
            status="success", message="Updated", payload=_household_view(db, household)
        )

    def remove_member(self, db: Session, request: MemberRef, current_user: dict):
        household = self._household(db, current_user["user_id"])
        member = self._member(household, request.member_id)
        if member is None:
            return _error(status.HTTP_404_NOT_FOUND, "That person is not in your household.")
        if member.linked_user_id == household.owner_id:
            return _error(status.HTTP_409_CONFLICT, "You are always in your own household.")

        db.delete(member)
        db.commit()
        db.refresh(household)
        refresh_family_portions(db, household)
        return HouseholdResponse(
            status="success", message="Removed", payload=_household_view(db, household)
        )

    async def suggest_plan(self, db: Session, current_user: dict, foods_loader):
        """One week for the whole household, with everyone's portion of it.

        ``foods_loader`` is the planner's, so the same food pool feeds both.
        """
        owner_id = current_user["user_id"]
        household = self._household(db, owner_id)
        if household is None:
            return _error(status.HTTP_404_NOT_FOUND, "Set up your household first.", FamilyPlanResponse)

        targets, problems = household_targets(db, household)
        if problems:
            names = {m.id: m.display_name for m in household.members}
            detail = " ".join(problems.values())
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=FamilyPlanResponse(
                    status="warning",
                    message=f"Finish {', '.join(names[i] for i in problems)}'s details first. {detail}",
                    payload=[],
                ).model_dump(),
            )

        members = household.members
        foods = foods_loader(db)
        union = lambda field: sorted({v for m in members for v in (getattr(m, field) or [])})
        outcome = MealPlanHelpers.filter_with_diagnostics(
            union("dietary_restrictions"), union("allergies"), union("medical_conditions"), foods
        )
        if not outcome.is_viable:
            alone = [
                m.display_name for m in members
                if not MealPlanHelpers.filter_with_diagnostics(
                    m.dietary_restrictions or [], m.allergies or [], m.medical_conditions or [], foods
                ).is_viable
            ]
            lead = (
                f"{', '.join(alone)}'s needs on their own leave too few foods. "
                if alone else
                "Everyone's needs together leave too few foods to plan a varied week. "
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=FamilyPlanResponse(
                    status="warning", message=lead + outcome.explain(), payload=[]
                ).model_dump(),
            )

        owner = owner_member(household)
        reference = reference_kcal(targets, owner.id if owner else None)
        weight = targets[owner.id].weight_kg if owner and owner.id in targets else None
        iso_year, iso_week, _ = date.today().isocalendar()

        days = await MealPlanHelpers.generate_user_meal_plan(
            db,
            outcome.foods,
            reference,
            (owner.body_goal if owner else None) or "MAINTENANCE",
            weight_kg=weight,
            seed_parts=(owner_id, "family", iso_year, iso_week),
            standings=standings_for(db, owner_id),
        )
        people = [(m.id, m.display_name, targets[m.id].kcal) for m in members]
        return FamilyPlanResponse(
            status="success",
            message="Family plan suggested",
            payload=FamilyPlanSuggestion(
                household_id=household.id,
                family_reference_kcal=reference,
                members=[
                    FamilyMemberTarget(
                        member_id=m.id, name=m.display_name,
                        target_kcal=targets[m.id].kcal, source=targets[m.id].source,
                    )
                    for m in members
                ],
                meal_plan=with_portions(days, people, reference),
            ),
        )

    # ── Helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _member(household, member_id) -> Optional[HouseholdMemberModel]:
        if household is None:
            return None
        return next((m for m in household.members if m.id == member_id), None)

    @staticmethod
    def _may_link(db: Session, owner_id: str, user_id: str) -> bool:
        if user_id == owner_id:
            return True
        plan = db.query(MealPlanModel).filter(MealPlanModel.user_id == owner_id).first()
        if plan is None:
            return False
        return db.query(MealPlanShareModel).filter(
            MealPlanShareModel.meal_plan_id == plan.id,
            MealPlanShareModel.user_id == user_id,
            MealPlanShareModel.status == ShareStatus.ACCEPTED.value,
        ).first() is not None

    @staticmethod
    def _apply(member: HouseholdMemberModel, details) -> None:
        for field in (
            "display_name", "age", "sex", "weight_kg", "height_cm", "activity_level",
            "body_goal", "tdee", "allergies", "dietary_restrictions", "medical_conditions",
        ):
            if field in details.model_fields_set:
                value = getattr(details, field)
                if field == "display_name" and value:
                    value = value.strip()
                if field in ("allergies", "dietary_restrictions", "medical_conditions"):
                    value = value or []
                if value is None and field in ("activity_level", "body_goal"):
                    continue
                setattr(member, field, value)
        if member.activity_level is None:
            member.activity_level = "sedentary"
        if member.body_goal is None:
            member.body_goal = "MAINTENANCE"
