"""Who is making the current request, and from where.

The middleware opens a context for each request; reading a valid token fills in
the caller. That happens in utils.jwt_utils, which both the auth dependency and
the controllers that parse the header themselves go through, so every signed-in
request is identified without each route passing the caller along.

Outside a request (scripts, scheduled jobs) there is no context, and the code
that reads it does nothing.
"""

import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Optional

from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)


@dataclass
class RequestContext:
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    claims: Optional[dict] = None


_current: ContextVar[Optional[RequestContext]] = ContextVar("request_context", default=None)


def current() -> Optional[RequestContext]:
    return _current.get()


def identify(claims: dict) -> None:
    """Note whose token this request carried."""
    context = _current.get()
    # The object is changed rather than replaced: a controller runs in a copy
    # of the context, and the middleware would not see a new value set there.
    if context is not None and claims.get("user_id"):
        context.claims = claims


class RequestContextMiddleware:
    """Opens the context, and reports who called once the request is done.

    The address is the one uvicorn resolved, so it is the real client only when
    the proxy is named in FORWARDED_ALLOW_IPS (see start.sh).
    """

    def __init__(self, app, on_identified: Optional[Callable[[str], None]] = None) -> None:
        self.app = app
        self.on_identified = on_identified

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        agent = dict(scope.get("headers") or []).get(b"user-agent", b"").decode("latin-1")
        context = RequestContext(
            ip_address=client[0][:45] if client else None,
            user_agent=agent[:255] or None,
        )
        token = _current.set(context)
        try:
            await self.app(scope, receive, send)
        finally:
            _current.reset(token)
            if context.claims and self.on_identified is not None:
                try:
                    await run_in_threadpool(self.on_identified, str(context.claims["user_id"]))
                except Exception:
                    logger.warning("Could not note activity", exc_info=True)
