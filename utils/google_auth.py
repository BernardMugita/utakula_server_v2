"""Verification of Google Sign-In ID tokens.

The client sends an ID token minted by Google Sign-In (``iss`` is
``accounts.google.com``). Verifying one means checking its signature against
Google's published certificates, that it was issued *for this application*, and
that it has not expired. ``google-auth`` does the first and last; the audience
allowlist below does the second, because a mobile app can present a token minted
for its Android, iOS or web client ID and all three are legitimate.

Note this is not the same as ``firebase_admin.auth.verify_id_token``, which
verifies Firebase-issued tokens (``iss`` is ``securetoken.google.com/<project>``)
and would reject every token this client sends.
"""

import logging
import os

logger = logging.getLogger(__name__)

VALID_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


def allowed_audiences(raw: str | None = None) -> list[str]:
    """Client IDs this backend accepts tokens for, from GOOGLE_CLIENT_ID.

    Accepts a comma-separated list so the Android, iOS and web client IDs can
    share one deployment.
    """
    raw = os.getenv("GOOGLE_CLIENT_ID") if raw is None else raw
    if not raw:
        return []
    return [audience.strip() for audience in raw.split(",") if audience.strip()]


def _library_verifier(token: str) -> dict:
    """Check signature, issuer and expiry against Google's published keys."""
    # Imported lazily so this module stays importable (and testable) without the
    # google-auth transport stack loaded.
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token

    # audience=None: the audience is checked against the allowlist by the caller
    # so that several client IDs can share one backend. Everything else — the
    # signature, the issuer and the expiry — is enforced here.
    return google_id_token.verify_oauth2_token(
        token, google_requests.Request(), audience=None
    )


def verify_google_id_token(token: str, verifier=None) -> dict:
    """Verify a Google ID token.

    Returns ``{"status": "success", "data": claims}`` or
    ``{"status": "error", "message": ...}``. The message is safe to show a
    caller — it never carries exception detail.
    """
    audiences = allowed_audiences()
    if not audiences:
        logger.error(
            "GOOGLE_CLIENT_ID is not set; refusing to accept Google sign-in tokens."
        )
        return {
            "status": "error",
            "message": "Google sign-in is not configured on this server",
        }

    verify = verifier or _library_verifier

    try:
        claims = verify(token)
    except Exception as exc:
        # Covers a bad signature, an expired token and a malformed one alike.
        logger.warning("Google ID token rejected: %s", exc)
        return {"status": "error", "message": "Invalid Google token"}

    if claims.get("iss") not in VALID_ISSUERS:
        logger.warning("Google ID token has unexpected issuer: %r", claims.get("iss"))
        return {"status": "error", "message": "Invalid token issuer"}

    if claims.get("aud") not in audiences:
        logger.warning(
            "Google ID token audience %r is not in the allowlist", claims.get("aud")
        )
        return {
            "status": "error",
            "message": "Token was not issued for this application",
        }

    # google_sign_up links a Google identity to an existing account by email, so
    # an unverified address would let someone claim another user's account.
    if not claims.get("email_verified", False):
        logger.warning("Google ID token has an unverified email address")
        return {"status": "error", "message": "Google account email is not verified"}

    return {"status": "success", "data": claims}
