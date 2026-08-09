# user_routes.py
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from schemas.user_schema import (
    AuthResponse,
    GoogleOAuthRequest,
    OTPRequest,
    ResetPasswordRequest,
    UserAuthorize,
    UserCreate,
    RegisterResponse
)
from connect import SessionLocal
from controllers.auth_controller import AuthController
from utils.rate_limit import RateLimit

router = APIRouter()
auth_controller = AuthController()

# Per-client limits. These endpoints are unauthenticated, so without them a
# caller gets unlimited password guesses, unlimited reset-code guesses, and an
# unlimited supply of outbound email on our SMTP reputation.
signup_limit = RateLimit("auth:create_account", max_requests=10, window_seconds=3600)
login_limit = RateLimit("auth:authorize", max_requests=10, window_seconds=60)
google_limit = RateLimit("auth:google", max_requests=20, window_seconds=60)
otp_request_limit = RateLimit("auth:generate_otp", max_requests=3, window_seconds=900)
reset_limit = RateLimit("auth:reset_password", max_requests=10, window_seconds=900)


# Dependency to get the SQLAlchemy session
def get_db_connection():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# The handlers below deliberately do not wrap the controller in try/except.
# They used to catch HTTPException and *return* the exception object, which
# FastAPI cannot serialise into a response; letting it propagate gives the
# status code and JSON body the controller actually asked for.

@router.post(
    "/auth/create_account",
    response_model=RegisterResponse,
    dependencies=[Depends(signup_limit)],
)
async def create_user(user: UserCreate, db: Session = Depends(get_db_connection)):
    return auth_controller.create_user_account(user, db)

@router.post(
    "/auth/authorize_account",
    response_model=AuthResponse,
    dependencies=[Depends(login_limit)],
)
async def authorize_user_account(user: UserAuthorize, db: Session = Depends(get_db_connection)):
    return auth_controller.authorize_user_account(user, db)

@router.post(
    "/auth/google_oauth_login",
    response_model=AuthResponse,
    dependencies=[Depends(google_limit)],
)
async def google_oauth_login(
    google_data: GoogleOAuthRequest,
    db: Session = Depends(get_db_connection)
):
    data = google_data.model_dump()
    return auth_controller.google_sign_up(data, db)

@router.post(
    "/auth/generate_otp",
    response_model=AuthResponse,
    dependencies=[Depends(otp_request_limit)],
)
async def generate_otp_for_password_reset(
    otp_data: OTPRequest,
    db: Session = Depends(get_db_connection)
):
    return auth_controller.request_otp(db, otp_data)

@router.post(
    "/auth/reset_password",
    response_model=AuthResponse,
    dependencies=[Depends(reset_limit)],
)
async def reset_user_password(
    reset_data: ResetPasswordRequest,
    db: Session = Depends(get_db_connection)
):
    return auth_controller.reset_user_password(db, reset_data)
