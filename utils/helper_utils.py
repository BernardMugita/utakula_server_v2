import os
from pathlib import Path
import firebase_admin
from firebase_admin import credentials
import logging
from typing import Dict

from utils.google_auth import verify_google_id_token
from utils.jwt_utils import decode_access_token

logger = logging.getLogger(__name__)

# Falls back to a path next to this checkout so a developer without the variable
# set still works, but deployments should point FIREBASE_CREDENTIALS at the file.
DEFAULT_FIREBASE_CREDENTIALS = Path(__file__).resolve().parent.parent / "firebaseCreds.json"


class HelperUtils:
    def validate_JWT(self, token: str):
        """Validate a JWT issued by this application.

        Retained for the controllers that still parse the header themselves;
        new routes should depend on utils.auth_dependency.get_current_user
        instead. Both read tokens through utils.jwt_utils, so there is only one
        implementation to keep correct.
        """
        return decode_access_token(token)

    def initialize_firebase(self):
        """Initialize Firebase Admin SDK."""
        logger.info("Initializing Firebase Admin SDK")
        credentials_path = os.getenv("FIREBASE_CREDENTIALS", str(DEFAULT_FIREBASE_CREDENTIALS))
        try:
            if not firebase_admin._apps:
                cred = credentials.Certificate(credentials_path)
                firebase_admin.initialize_app(cred)
                logger.info("Firebase Admin SDK initialized successfully")
            else:
                logger.info("Firebase Admin SDK already initialized")
        except Exception as e:
            # Left non-fatal so the API still serves everything that is not push
            # notifications, but the resolved path is logged so a missing or
            # misplaced credentials file is diagnosable from the startup log.
            logger.error(
                "Error initializing Firebase Admin SDK from %s: %s", credentials_path, e
            )

    @staticmethod
    def decode_google_jwt(token: str) -> Dict:
        """Verify a Google ID token and return its claims.

        Delegates to utils.google_auth, which checks the signature against
        Google's published keys, the audience against GOOGLE_CLIENT_ID, and the
        issuer and expiry. This previously only base64-decoded the payload and
        checked the issuer string, which meant a hand-written token naming any
        email address was accepted.
        """
        return verify_google_id_token(token)
