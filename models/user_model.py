from datetime import datetime
from email.policy import default
import uuid
from sqlalchemy import DateTime, String
from sqlalchemy.orm import relationship, Mapped, mapped_column
from passlib.context import CryptContext
from models.models import Base
from utils.otp_utils import is_otp_token
from models.notification_model import NotificationModel
from models.user_metrics_model import UserMetricsModel
from models.meal_plan_model import MealPlanModel

# Configure the password hashing context
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

class LoginType:
    PASSWORD = "password"
    GOOGLE_OAUTH = "google_oauth"
    BOTH = "both"
 
class UserModel(Base):
    __tablename__ = 'users'
    
    id: Mapped[str] = mapped_column(
        String(36), 
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
        unique=True,
        name='user_id'
    )
    username: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="user")
    email: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    _password_hash: Mapped[str] = mapped_column(String(100), name="password", nullable=True)
    # A pending password reset (utils/otp_utils), separate from the password so
    # that asking for a code changes nothing: anyone can ask for anyone's.
    reset_code: Mapped[str] = mapped_column(String(100), nullable=True)
    device_token: Mapped[str] = mapped_column(String(255), nullable=True)
    
    #google oauth fields
    google_oauth_id: Mapped[str] = mapped_column(String(100), nullable=True, unique=True)
    login_type: Mapped[LoginType] = mapped_column(String(20), nullable=False, default=LoginType.PASSWORD)
    # The plan the dashboard shows: the user's own (null) or one shared with
    # them. Not a foreign key — meal_plan already points at users, and a key
    # back would make the two tables a cycle. Every read checks it through
    # controllers.helpers.plan_choice, so a stale id falls back to their own.
    active_meal_plan_id: Mapped[str] = mapped_column(String(36), nullable=True)

    # All UTC, and null on accounts older than these columns: the dates were not
    # recorded then. No server default, which would stamp those accounts with
    # the day of the migration.
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, default=datetime.utcnow)
    # When the account's details last changed. Signing in does not move it.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=True, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    last_login_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    # Later than last_login_at for most: a token lasts days. Accurate to a few
    # minutes; see controllers.helpers.auth_events.
    last_active_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    # Set while an admin has the account shut out (utils.current_role). The
    # reason is for admins; the person is only told to contact support.
    suspended_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    suspended_reason: Mapped[str] = mapped_column(String(255), nullable=True)

    # Relationships
    meal_plan = relationship("MealPlanModel", back_populates="user", uselist=False, cascade="all, delete-orphan")
    notifications = relationship("NotificationModel", back_populates="user", uselist=False, cascade="all, delete-orphan")
    metrics = relationship("UserMetricsModel", back_populates="user", cascade="all, delete-orphan")
    
    def __init__(self, username: str, email: str, password: str = None, **kwargs):
        super().__init__(**kwargs)
        self.username = username
        self.email = email
        if password:
            self.set_password(password)
            
        self.role = kwargs.get('role', 'user')
        self.device_token = kwargs.get('device_token')
        self.google_oauth_id = kwargs.get('google_oauth_id')
        
        if self.google_oauth_id and password:
            self.login_type = LoginType.BOTH
        elif self.google_oauth_id:
            self.login_type = LoginType.GOOGLE_OAUTH
        else:
            self.login_type = LoginType.PASSWORD

    def set_password(self, password: str):
        """Hashes and stores the user's password."""
        self._password_hash = pwd_context.hash(password)

    def verify_password(self, password: str) -> bool:
        """Verifies the provided password against the stored hash."""
        if not self._password_hash:
            # Google-only accounts have no password to verify against.
            return False
        if is_otp_token(self._password_hash):
            # Reset codes used to be kept here; an account left with one has no
            # password until it is reset.
            return False
        return pwd_context.verify(password, self._password_hash)
    
    def to_dict(self):
        new_user = {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "role": self.role,
            "device_token": self.device_token,
            "google_oauth_id": self.google_oauth_id
        }
        
        return new_user
