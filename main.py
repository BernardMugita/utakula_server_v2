from fastapi import FastAPI
from contextlib import asynccontextmanager
from routes.auth_routes import router as auth_router
from routes.user_routes import router as user_router
from routes.user_metrics_routes import router as user_metrics_router
from routes.food_routes import router as food_router
from routes.calorie_routes import router as calorie_router
from routes.meal_plan_routes import router as meal_plan_router
from routes.chat_routes import router as chat_router
from routes.notification_routes import router as notification_router
from routes.membership_routes import router as membership_router
from routes.payment_routes import router as payment_router
from routes.subscription_routes import router as subscription_router
from routes.support_routes import router as support_router
from routes.pantry_routes import router as pantry_router
from routes.athlete_routes import router as athlete_router
from routes.alert_routes import router as alert_router
from routes.meal_plan_share_routes import router as meal_plan_share_router
from routes.plan_choice_routes import router as plan_choice_router
from routes.household_routes import router as household_router
from routes.health_routes import router as health_router
from routes.stats_routes import router as stats_router
from routes.admin_routes import router as admin_router
from routes.shop_routes import router as shop_router
from routes.account_routes import router as account_router
from fastapi.middleware.cors import CORSMiddleware
from apscheduler.triggers.cron import CronTrigger
from controllers.helpers import audit  # noqa: F401  importing it starts the audit log
from controllers.helpers import admin_alerts, api_health, chat_history
from controllers.helpers.auth_events import purge_job, touch
from controllers.helpers.blend_reminders import blend_reminder_job
from controllers.helpers.notification_scheduler import TIMEZONE, NotificationScheduler
from utils.helper_utils import HelperUtils
from utils.request_context import RequestContextMiddleware
from connect import SessionLocal, check_connection
import logging
import os
from pathlib import Path


def _configure_logging() -> None:
    """Configure logging once, at the entrypoint, not in imported modules.

    Several library modules used to call logging.basicConfig at import time,
    three of them with filename='logs/logs.log'. Only the first call has any
    effect, so whichever module imported first won and the file handler was
    silently never installed. Worse, on a checkout with no logs/ directory —
    it is gitignored — importing those modules first raised FileNotFoundError
    and took the process down.

    Set LOG_FILE to write to disk; the directory is created if missing.
    """
    handlers: list[logging.Handler] = [logging.StreamHandler()]

    log_file = os.getenv("LOG_FILE")
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path))

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=handlers,
    )


_configure_logging()

# Setup logger
logger = logging.getLogger(__name__)

helper_utils = HelperUtils()
helper_utils.initialize_firebase()
notification_scheduler = NotificationScheduler()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    if check_connection():
        logger.info("✅ Database reachable")
    notification_scheduler.start()
    logger.info("✅ Notification scheduler started")
    print("Notification scheduler started")
    
    # Reload all user notification schedules
    db = SessionLocal()
    try:
        logger.info("🔄 Reloading user notification schedules...")
        notification_scheduler.reload_all_user_notifications(db)
        logger.info("✅ User notification schedules reloaded")
    except Exception as e:
        logger.error(f"❌ Error reloading notification schedules: {e}")
    finally:
        db.close()

    # Athlete-0 blend and streak reminders: one sweep for everyone, rather
    # than a job per user, so profile edits need no rescheduling.
    notification_scheduler.scheduler.add_job(
        blend_reminder_job,
        trigger=CronTrigger(minute="*/5", timezone=TIMEZONE),
        id="athlete_blend_reminders",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        purge_job,
        trigger=CronTrigger(hour=3, minute=15, timezone=TIMEZONE),
        id="auth_event_purge",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        admin_alerts.sweep_job,
        trigger=CronTrigger(minute=f"2-59/{admin_alerts.SWEEP_MINUTES}", timezone=TIMEZONE),
        id="admin_alerts",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        admin_alerts.purge_job,
        trigger=CronTrigger(hour=3, minute=20, timezone=TIMEZONE),
        id="admin_alert_purge",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        api_health.flush_job,
        trigger=CronTrigger(second=30, timezone=TIMEZONE),
        id="api_health",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        api_health.purge_job,
        trigger=CronTrigger(hour=3, minute=25, timezone=TIMEZONE),
        id="api_health_purge",
        replace_existing=True,
    )
    notification_scheduler.scheduler.add_job(
        chat_history.purge_job,
        trigger=CronTrigger(hour=3, minute=30, timezone=TIMEZONE),
        id="chat_history_purge",
        replace_existing=True,
    )
    
    yield
    
    # Shutdown
    notification_scheduler.stop()
    api_health.flush_job()  # the last minute's counts
    logger.info("❌ Notification scheduler stopped")
    print("Notification scheduler stopped")

app = FastAPI(lifespan=lifespan)

# Requests, errors and slow answers, for the admin site. Added first, so it sits
# closest to the routes.
app.add_middleware(api_health.ApiHealthMiddleware)

# Who is calling and from where, for the audit log, sign-in history and last-active times.
app.add_middleware(RequestContextMiddleware, on_identified=touch)

# Browser origins allowed to call the API: the website and, later, the admin
# site. The mobile app is not a browser and needs no entry. Unset means none.
_cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

@app.get("/")
async def root():
    return {"message": "Where is the food"}

app.include_router(auth_router)
app.include_router(user_router)
app.include_router(user_metrics_router)
app.include_router(food_router)
app.include_router(calorie_router)
app.include_router(meal_plan_router)
app.include_router(notification_router)
app.include_router(chat_router)
app.include_router(membership_router)
app.include_router(payment_router)
app.include_router(subscription_router)
app.include_router(support_router)
app.include_router(pantry_router)
app.include_router(athlete_router)
app.include_router(alert_router)
app.include_router(meal_plan_share_router)
app.include_router(plan_choice_router)
app.include_router(household_router)
app.include_router(health_router)
app.include_router(stats_router)
app.include_router(admin_router)
app.include_router(shop_router)
app.include_router(account_router)
