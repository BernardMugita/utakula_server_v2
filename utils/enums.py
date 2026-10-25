from enum import Enum

class BodyGoal(str, Enum):
    WEIGHT_LOSS = "Weight Loss"
    MUSCLE_GAIN = "Muscle Gain"
    MAINTENANCE = "Maintenance"

class TrainingFocus(str, Enum):
    ENDURANCE = "endurance"
    STRENGTH = "strength"
    TEAM_SPORT = "team_sport"
    GENERAL = "general"

class BlendSlot(str, Enum):
    PRE = "pre"
    POST = "post"

class SessionDuration(str, Enum):
    SHORT = "short"      # under 45 min
    NORMAL = "normal"    # 45–90 min
    LONG = "long"        # over 90 min
    
class DietaryRestriction(str, Enum):
    VEGAN = "vegan"
    VEGETARIAN = "vegetarian"
    PESCATARIAN = "pescatarian"
    GLUTEN_FREE = "gluten_free"
    DAIRY_FREE = "dairy_free"
    NUT_FREE = "nut_free"
    HALAL = "halal"
    KOSHER = "kosher"
    KETO = "keto"
    PALEO = "paleo"
    
class FoodAllergy(str, Enum):
    """Common food allergies"""
    GLUTEN = "gluten"
    DAIRY = "dairy"
    EGGS = "eggs"
    PEANUTS = "peanuts"
    TREE_NUTS = "tree_nuts"  # Almonds, walnuts, cashews, etc.
    SOY = "soy"
    SHELLFISH = "shellfish"
    FISH = "fish"
    SESAME = "sesame"
    WHEAT = "wheat"

class MedicalDietaryCondition(str, Enum):
    """Medical conditions requiring dietary modifications"""
    DIABETES = "diabetes"
    HYPERTENSION = "hypertension"  # High blood pressure
    HIGH_CHOLESTEROL = "high_cholesterol"
    CELIAC_DISEASE = "celiac_disease"  # Autoimmune gluten intolerance
    LACTOSE_INTOLERANCE = "lactose_intolerance"
    IBS = "ibs"  # Irritable Bowel Syndrome
    GERD = "gerd"  # Acid reflux
    KIDNEY_DISEASE = "kidney_disease"
    HEART_DISEASE = "heart_disease"
    GOUT = "gout"

class MembershipType(str, Enum):
    PLUS = "plus"
    PLUS_MONTHLY = "plus monthly"
    PLUS_ANNUALY = "plus annually"
    ELITE = "elite"
    ELITE_MONTHLY = 'elite monthly'
    ELITE_ANNUALY = 'elite annually'

class BillingCycle(str, Enum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"

class SubscriptionStatus(str, Enum):
    TRIAL = "trial"  # 14-day free trial
    ACTIVE = "active"  # Paid and active
    GRACE_PERIOD = "grace_period"  # 7 days after payment failure
    EXPIRED = "expired"  # Hard cutoff after grace period
    CANCELLED = "cancelled"  # User cancelled but still has access until end date

class PaymentMethod(str, Enum):
    MPESA = "mpesa"
    STRIPE = "stripe"
    OTHER = "other"

class PaymentStatus(str, Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    REFUNDED = "refunded"

class BlendOrderStatus(str, Enum):
    AWAITING_PAYMENT = "awaiting_payment"  # M-PESA prompt sent, not yet paid
    PAYMENT_FAILED = "payment_failed"      # cancelled, wrong PIN, timed out
    CONFIRMED = "confirmed"                # paid; queued for packing
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"                # by an admin, after payment


class TrainingDay(str, Enum):
    MONDAY = "mon"
    TUESDAY = "tue"
    WEDNESDAY = "wed"
    THURSDAY = "thu"
    FRIDAY = "fri"
    SATURDAY = "sat"
    SUNDAY = "sun"


class AlertType(str, Enum):
    """What an in-app alert is about. The app picks its icon and action off it."""
    PLAN_INVITE = "plan_invite"            # someone wants to share a plan with you
    INVITE_ACCEPTED = "invite_accepted"    # to the owner
    INVITE_DECLINED = "invite_declined"    # to the owner
    MEMBER_LEFT = "member_left"            # to the owner
    MEMBER_REMOVED = "member_removed"      # to the member the owner removed
    PLAN_UPDATED = "plan_updated"          # a plan you share in changed
    ACCESS_PAUSED = "access_paused"        # sharing on a plan stopped
    ACCESS_RESUMED = "access_resumed"      # and started again
    ORDER_UPDATE = "order_update"          # a blend kit order moved on
    SUBSCRIPTION_ENDING = "subscription_ending"  # will not renew, ends soon
    SUBSCRIPTION_GRACE = "subscription_grace"    # did not renew; grace started
    SUBSCRIPTION_ENDED = "subscription_ended"    # back on Free



class ShareStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    REVOKED = "revoked"    # the owner removed them
    LEFT = "left"          # they removed themselves
    EXPIRED = "expired"    # never answered


class ShareRole(str, Enum):
    VIEWER = "viewer"
    EDITOR = "editor"      # the owner turns this on per member
