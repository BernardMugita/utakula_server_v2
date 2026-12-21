"""Authentication expressed as a route dependency.

Every controller method currently re-implements the same three lines — check the
``Bearer `` prefix, slice the header, validate the token — about thirty times
over. That duplication is how the payment endpoints came to validate a token and
then never check who it belonged to: the authentication half was copied and the
authorisation half was not.

Declaring auth in the route signature instead puts the contract in one place,
publishes it to the generated OpenAPI schema, and makes an unauthenticated route
a visible absence rather than an invisible omission.

Migrating a controller method:

    # before
    def get_thing(self, db, authorization: str = Header(...)):
        if not authorization.startswith("Bearer "):
            raise HTTPException(403, ...)
        payload = utils.validate_JWT(authorization[7:])
        user_id = payload['user_id']

    # after — route side
    @router.post("/things/get")
    async def get_thing(db=Depends(get_db_connection),
                        current_user: dict = Depends(get_current_user)):
        return controller.get_thing(db, current_user)

    # after — controller side
    def get_thing(self, db, current_user: dict):
        user_id = current_user['user_id']

The payment routes are migrated as a worked example. The remaining routers still
use the header-parsing pattern and should move over as they are next touched.
"""

import hmac
import os

from fastapi import Depends, Header, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from utils.jwt_utils import decode_access_token

# auto_error=False so a missing header produces our own 401 with a
# WWW-Authenticate challenge rather than the default 403.
bearer_scheme = HTTPBearer(auto_error=False)

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    """Resolve the caller from the Authorization header, or reject the request."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _UNAUTHENTICATED

    # In a thread because it reads the database. Waiting for a connection on the
    # event loop would stop the other requests from handing theirs back.
    claims = await run_in_threadpool(decode_access_token, credentials.credentials)

    if not claims.get("user_id"):
        # A signed token without an identity cannot authorise anything.
        raise _UNAUTHENTICATED

    return claims


async def require_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """Resolve the caller and require the admin role."""
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to access this route",
        )
    return current_user


async def require_internal_key(
    provided_key: str = Header(default="", alias="X-Internal-Key"),
) -> None:
    """Guard for endpoints a scheduler calls, never a user.

    Fails closed: if INTERNAL_API_KEY is unset the endpoint is unreachable
    rather than open, so forgetting to configure it cannot silently expose a
    job that rewrites subscription state.
    """
    expected = os.getenv("INTERNAL_API_KEY")

    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal endpoints are disabled: INTERNAL_API_KEY is not configured",
        )

    if not hmac.compare_digest(provided_key, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid internal key",
        )


def require_feature(feature, write: bool = True):
    """Guard a route behind a paid feature.

    Reads (``write=False``) stay open to a lapsed subscriber whose tier included
    the feature, so they can still see what they built; writes need a live
    subscription. Either way a refusal is a 402 the app can turn into a paywall.
    The rules themselves live in ``controllers.helpers.feature_access``.
    """

    async def dependency(current_user: dict = Depends(get_current_user)) -> dict:
        # Imported here so this module loads without the controller and
        # database layers, which nothing else in it needs.
        from controllers.helpers.feature_access import ensure_access, is_admin

        # Admins skip the gate without a database round trip.
        if is_admin(current_user.get("role")):
            return current_user

        from connect import SessionLocal

        db = SessionLocal()
        try:
            ensure_access(db, current_user["user_id"], feature, write=write)
        finally:
            db.close()
        return current_user

    # Exposed so a test can read each route's gate off the router.
    dependency.feature = feature
    dependency.write = write
    return dependency


def require_pantry(write: bool = True):
    """``require_feature(Feature.PANTRY)``, checked against whoever pays for it.

    A member cooking from a shared plan uses its owner's pantry, so it is the
    owner's subscription that decides; see ``controllers.helpers.pantry_scope``.
    """
    from controllers.helpers.feature_access import Feature

    async def dependency(current_user: dict = Depends(get_current_user)) -> dict:
        from connect import SessionLocal
        from controllers.helpers.pantry_scope import ensure_pantry_access

        db = SessionLocal()
        try:
            ensure_pantry_access(db, current_user["user_id"], write=write,
                                 role=current_user.get("role"))
        finally:
            db.close()
        return current_user

    dependency.feature = Feature.PANTRY
    dependency.write = write
    return dependency
