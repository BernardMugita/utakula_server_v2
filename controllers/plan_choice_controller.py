"""Choosing the active plan and the plan reminders read. Free for everyone."""

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from controllers.helpers import plan_choice
from models.notification_model import NotificationModel
from models.user_model import UserModel
from schemas.plan_choice_schema import PlanChoice, PlanChoiceRequest, PlanChoiceResponse


class PlanChoiceController:
    def get_choice(self, db: Session, current_user: dict):
        return PlanChoiceResponse(
            status="success", message="Plan choice", payload=self._choice(db, current_user["user_id"])
        )

    def set_active(self, db: Session, request: PlanChoiceRequest, current_user: dict):
        user_id = current_user["user_id"]
        if request.meal_plan_id and not plan_choice.usable_plan(db, user_id, request.meal_plan_id):
            return self._unusable()

        user = db.get(UserModel, user_id)
        own = plan_choice.own_plan(db, user_id)
        # Choosing one's own plan is the default, stored as such.
        chosen = request.meal_plan_id
        user.active_meal_plan_id = None if (own and chosen == own.id) else chosen
        db.commit()
        return PlanChoiceResponse(
            status="success", message="Active plan set", payload=self._choice(db, user_id)
        )

    def set_reminder(self, db: Session, request: PlanChoiceRequest, current_user: dict):
        user_id = current_user["user_id"]
        if request.meal_plan_id and not plan_choice.usable_plan(db, user_id, request.meal_plan_id):
            return self._unusable()

        settings = db.query(NotificationModel).filter(NotificationModel.user_id == user_id).first()
        if settings is None:
            # Reminders are switched on elsewhere; the choice waits for them.
            settings = NotificationModel(
                user_id=user_id, notifications_enabled=False, notification_for=[], scheduled_jobs=[]
            )
            db.add(settings)
        settings.reminder_meal_plan_id = request.meal_plan_id
        db.commit()
        return PlanChoiceResponse(
            status="success", message="Reminder plan set", payload=self._choice(db, user_id)
        )

    def _choice(self, db: Session, user_id: str) -> PlanChoice:
        own = plan_choice.own_plan(db, user_id)
        active = plan_choice.active_plan(db, user_id)
        reminder = plan_choice.reminder_plan(db, user_id)
        settings = db.query(NotificationModel).filter(NotificationModel.user_id == user_id).first()
        explicit = plan_choice.usable_plan(
            db, user_id, settings.reminder_meal_plan_id if settings else None
        )
        return PlanChoice(
            own_meal_plan_id=own.id if own else None,
            active_meal_plan_id=active.id if active else None,
            reminder_meal_plan_id=reminder.id if reminder else None,
            reminders_follow_active=explicit is None,
        )

    def _unusable(self):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content=PlanChoiceResponse(
                status="error",
                message="That plan is not yours or shared with you.",
                payload="",
            ).model_dump(),
        )
