"""Issuing and validating the application's own access tokens.

Kept separate from HelperUtils so that anything needing token handling does not
have to import the Firebase SDK, which HelperUtils pulls in at module scope.
"""

import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, status

from utils import current_role, request_context

ALGORITHM = "HS256"
DEFAULT_TTL = timedelta(days=4)


def _secret() -> str:
    secret = os.getenv("ACCESS_SECRET")
    if not secret:
        raise RuntimeError("ACCESS_SECRET is not configured; cannot issue or read tokens.")
    return secret


def create_access_token(claims: dict, ttl: timedelta = DEFAULT_TTL) -> str:
    """Sign ``claims`` into an access token with an absolute expiry."""
    payload = dict(claims)
    payload["exp"] = datetime.now(timezone.utc) + ttl
    return jwt.encode(payload, _secret(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Verify a token's signature and expiry and return its claims.

    The account is checked against the database, so suspending someone or
    removing an admin takes effect at once (utils.current_role). Also notes the caller on the current
    request, for the audit log and the record of who was active.
    """
    try:
        claims = jwt.decode(token, _secret(), algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired"
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token"
        )
    claims = current_role.confirm(claims)
    request_context.identify(claims)
    return claims
