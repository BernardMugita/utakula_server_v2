"""The database engine and session factory.

Importing this module opens no connection: create_engine is lazy, and the
first query is what connects. It used to run a test query at import, which
meant every route module, script and test needed a reachable database just to
load, and an outage at boot crashed the process before it could log anything.
Call check_connection() where a startup check is wanted.

Pooled connections are pinged before use and replaced after DB_POOL_RECYCLE
seconds, so a connection MySQL closed for idling (wait_timeout) is never handed
to a request as "server has gone away".
"""

import logging
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

load_dotenv()

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not configured; set it in the environment or .env.")

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=int(os.getenv("DB_POOL_RECYCLE", "1800")),
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def check_connection() -> bool:
    """Run a trivial query; log and return whether the database answered."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.error(f"Database connection failed: {e}")
        return False
