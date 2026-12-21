"""Whether a token's owner may still use it.

A token says who someone was when they signed in, and lasts days. On its own it
would keep a suspended customer or a removed admin in until it ran out, so the
account is read from the database on every signed-in request.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import select

logger = logging.getLogger(__name__)

SUSPENDED_MESSAGE = "This account is suspended. Please contact support."


@dataclass(frozen=True)
class Account:
    role: str
    suspended_at: Optional[datetime] = None


def stored_account(user_id: str) -> Optional[Account]:
    """The account as it stands now, or None if there is no such account."""
    # Imported here so reading a token does not need the database layer loaded.
    from connect import SessionLocal
    from models.user_model import UserModel

    db = SessionLocal()
    try:
        row = db.execute(
            select(UserModel.role, UserModel.suspended_at).where(UserModel.id == user_id)
        ).first()
        return Account(row.role, row.suspended_at) if row else None
    finally:
        db.close()


def confirm(claims: dict) -> dict:
    """The claims, if the account is still welcome, with an admin's current role."""
    if not claims.get("user_id"):
        return claims  # nobody's token; the caller refuses it
    try:
        account = stored_account(str(claims["user_id"]))
    except Exception:
        # Refused rather than trusted: this is the check that keeps people out.
        logger.exception("Could not confirm an account")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not confirm your access. Please try again.",
        )
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account no longer exists",
        )
    if account.suspended_at is not None:
        # 401, so the websites sign them out.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SUSPENDED_MESSAGE)
    if claims.get("role") == "admin":
        return {**claims, "role": account.role}
    # A new admin signs in again, for a token that says so.
    return claims
