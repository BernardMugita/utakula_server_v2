"""Every model, imported for the side effect of registering it.

SQLAlchemy resolves a relationship named by string — `relationship("Foo")` —
out of the declarative registry, and a class only joins that registry when its
module is imported. Resolution happens when mappers configure, on the first
query of the process rather than at import, so a missing name here surfaces as
a runtime InvalidRequestError somewhere unrelated: the symptom that reported
`FoodIngredientModel` was a notification reload.

Importing any submodule runs this file first, so listing every model here means
a controller that imports only the one model it needs still gets a complete
registry. `alembic/env.py` keeps its own list for metadata rather than relying
on this one.
"""

from .admin_alert_model import AdminAlertModel
from .api_health_model import ApiErrorModel, ApiStatModel
from .alert_model import AlertModel
from .audit_log_model import AuditLogModel
from .auth_event_model import AuthEventModel
from .athlete_profile_model import AthleteProfileModel
from .blend_log_model import BlendLogModel
from .blend_notification_log_model import BlendNotificationLogModel
from .blend_order_model import BlendOrderModel
from .calorie_model import CalorieModel
from .chat_model import ChatConversationModel, ChatMessageModel, ChatPendingChangeModel
from .costing_model import CostingSettingModel, CostItemModel, IngredientCostModel
from .ai_usage_model import AiUsageModel
from .dietary_profile_model import DietaryProfileModel
from .delivery_holiday_model import DeliveryHolidayModel
from .food_feedback_model import FoodFeedbackModel
from .food_ingredient_model import FoodIngredientModel
from .food_model import FoodModel
from .household_model import HouseholdMemberModel, HouseholdModel
from .meal_plan_day_model import MealPlanDayModel
from .meal_plan_food_item_model import MealPlanFoodItemModel
from .meal_plan_meal_model import MealPlanMealModel
from .meal_plan_model import MealPlanModel
from .meal_plan_share_model import MealPlanShareModel
from .meal_plan_invite_link_model import MealPlanInviteLinkModel
from .membership_model import MembershipModel
from .notification_model import NotificationModel
from .pantry_item_model import PantryItemModel
from .payment_history_model import PaymentHistoryModel
from .subscription_model import SubscriptionModel
from .user_activity_day_model import UserActivityDayModel
from .user_metrics_model import UserMetricsModel
from .user_model import UserModel

__all__ = [
    "AdminAlertModel",
    "ApiErrorModel",
    "ApiStatModel",
    "AlertModel",
    "AthleteProfileModel",
    "AuditLogModel",
    "AuthEventModel",
    "BlendLogModel",
    "BlendNotificationLogModel",
    "BlendOrderModel",
    "CalorieModel",
    "ChatConversationModel",
    "ChatMessageModel",
    "ChatPendingChangeModel",
    "DeliveryHolidayModel",
    "DietaryProfileModel",
    "FoodFeedbackModel",
    "FoodIngredientModel",
    "FoodModel",
    "HouseholdMemberModel",
    "HouseholdModel",
    "MealPlanDayModel",
    "MealPlanFoodItemModel",
    "MealPlanMealModel",
    "MealPlanModel",
    "MealPlanShareModel",
    "MealPlanInviteLinkModel",
    "MembershipModel",
    "NotificationModel",
    "PantryItemModel",
    "PaymentHistoryModel",
    "AiUsageModel",
    "SubscriptionModel",
    "UserActivityDayModel",
    "UserMetricsModel",
    "UserModel",
]
