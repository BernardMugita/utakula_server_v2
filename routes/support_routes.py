from fastapi import APIRouter, Depends
from schemas.support_schema import SupportRequest, SupportResponse
from controllers.support_controller import SupportController
from utils.rate_limit import RateLimit

router = APIRouter(
    prefix="/support",
    tags=["Support"]
)

support_controller = SupportController()

# This endpoint is unauthenticated and sends two emails per call through our own
# SMTP credentials, so without a limit it is an open relay and sustained abuse
# gets the sending domain blocklisted — taking reset codes down with it.
support_limit = RateLimit("support:submit", max_requests=3, window_seconds=900)

@router.post(
    "/submit",
    response_model=SupportResponse,
    dependencies=[Depends(support_limit)],
)
async def submit_support_request(request: SupportRequest):
    """
    Submit a help & support request.
    This will send an email to the support team and an acknowledgment to the user.
    """
    return support_controller.submit_request(request)
