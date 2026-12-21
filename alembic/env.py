"""Alembic environment.

The database URL is read from DATABASE_URL rather than alembic.ini, so the
credentials live in .env alongside the application's and are never committed.

Every model module is imported explicitly: Base.metadata only knows about a
table once its class has been defined, and an unimported model is silently
missing from autogenerate — which is how a schema drifts without anyone
noticing.
"""

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import engine_from_config, pool

# The project root, so `models.*` imports resolve when alembic runs.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from models.models import Base  # noqa: E402

# Importing for the side effect of registering each table on Base.metadata.
from models.user_model import UserModel  # noqa: E402,F401
from models.user_metrics_model import UserMetricsModel  # noqa: E402,F401
from models.food_model import FoodModel  # noqa: E402,F401
from models.calorie_model import CalorieModel  # noqa: E402,F401
from models.notification_model import NotificationModel  # noqa: E402,F401
from models.meal_plan_model import MealPlanModel  # noqa: E402,F401
from models.meal_plan_day_model import MealPlanDayModel  # noqa: E402,F401
from models.meal_plan_meal_model import MealPlanMealModel  # noqa: E402,F401
from models.meal_plan_food_item_model import MealPlanFoodItemModel  # noqa: E402,F401
from models.membership_model import MembershipModel  # noqa: E402,F401
from models.subscription_model import SubscriptionModel  # noqa: E402,F401
from models.payment_history_model import PaymentHistoryModel  # noqa: E402,F401
from models.pantry_item_model import PantryItemModel  # noqa: E402,F401
from models.food_feedback_model import FoodFeedbackModel  # noqa: E402,F401
from models.food_ingredient_model import FoodIngredientModel  # noqa: E402,F401
from models.athlete_profile_model import AthleteProfileModel  # noqa: E402,F401
from models.blend_log_model import BlendLogModel  # noqa: E402,F401
from models.blend_order_model import BlendOrderModel  # noqa: E402,F401
from models.blend_notification_log_model import BlendNotificationLogModel  # noqa: E402,F401
from models.delivery_holiday_model import DeliveryHolidayModel  # noqa: E402,F401
from models.dietary_profile_model import DietaryProfileModel  # noqa: E402,F401
from models.alert_model import AlertModel  # noqa: E402,F401
from models.meal_plan_share_model import MealPlanShareModel  # noqa: E402,F401
from models.household_model import HouseholdModel, HouseholdMemberModel  # noqa: E402,F401
from models.admin_alert_model import AdminAlertModel  # noqa: E402,F401
from models.api_health_model import ApiErrorModel, ApiStatModel  # noqa: E402,F401
from models.auth_event_model import AuthEventModel  # noqa: E402,F401
from models.user_activity_day_model import UserActivityDayModel  # noqa: E402,F401
from models.audit_log_model import AuditLogModel  # noqa: E402,F401
from models.chat_model import ChatConversationModel, ChatMessageModel, ChatPendingChangeModel  # noqa: E402,F401
from models.costing_model import CostingSettingModel, CostItemModel, IngredientCostModel  # noqa: E402,F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Alembic reads it from .env so credentials "
            "stay out of alembic.ini and out of version control."
        )
    return url


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it — useful for review."""
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = get_url()

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # Catch a column whose type or default drifted, not just missing
            # tables — the drift that is hardest to spot by eye.
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
