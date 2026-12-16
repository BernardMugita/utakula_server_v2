"""Whether someone whose token says "admin" still is one.

A token carries the role it was issued with and lasts days, so on its own it
would keep a removed admin in until it ran out. The role is therefore read from
the database whenever a token claims to be an admin's. Everyone else's token is
taken at its word: it can only understate what they may do.
"""

import logging
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import select

logger = logging.getLogger(__name__)


def stored_role(user_id: str) -> Optional[str]:
    """The account's role now, or None if there is no such account."""
    # Imported here so reading a token does not need the database layer loaded.
    from connect import SessionLocal
    from models.user_model import UserModel

    db = SessionLocal()
    try:
        return db.scalar(select(UserModel.role).where(UserModel.id == user_id))
    finally:
        db.close()


def confirm(claims: dict) -> dict:
    """The claims with an admin's role as it stands now."""
    if claims.get("role") != "admin":
        return claims
    try:
        role = stored_role(str(claims.get("user_id")))
    except Exception:
        # Refused rather than trusted: this is the check that keeps people out.
        logger.exception("Could not confirm an admin's role")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not confirm your access. Please try again.",
        )
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account no longer exists",
        )
    return {**claims, "role": role}
