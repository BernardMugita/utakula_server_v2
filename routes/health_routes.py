from fastapi import APIRouter
from fastapi.responses import JSONResponse

import connect

# For load balancers and uptime checks: no auth, and nothing but the database.
router = APIRouter(tags=["Health"])


@router.get("/health")
def health():
    """200 when the database answers, 503 when it does not.

    A plain def, so the blocking query runs on the threadpool rather than
    stalling the event loop.
    """
    if connect.check_connection():
        return {"status": "ok", "database": "ok"}
    return JSONResponse(status_code=503, content={"status": "unavailable", "database": "unreachable"})
