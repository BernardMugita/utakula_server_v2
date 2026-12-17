"""Makes the project importable as `utils.*`, `controllers.*` and so on.

Without this pytest puts only ``tests/`` on the path and every project import
fails.
"""

import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The token and OTP helpers refuse to run without a signing secret. Set a fixed
# one for the suite so tests never depend on the developer's .env.
os.environ.setdefault("ACCESS_SECRET", "test-secret-not-used-in-production")

# Route modules import connect, which needs a URL. Tests bring their own
# sessions, so point it at a throwaway database rather than the one in .env.
os.environ.setdefault("DATABASE_URL", "sqlite://")


def _stub_firebase() -> None:
    """Stand in for firebase_admin so controller modules are importable.

    utils.helper_utils imports the Firebase SDK at module scope and any
    controller that touches it inherits the dependency, which would otherwise
    make the controllers untestable without credentials and a network.
    """
    if "firebase_admin" in sys.modules:
        return

    firebase_admin = types.ModuleType("firebase_admin")
    firebase_admin._apps = {}
    firebase_admin.initialize_app = lambda *args, **kwargs: None

    credentials = types.ModuleType("firebase_admin.credentials")
    credentials.Certificate = lambda path: object()

    messaging = types.ModuleType("firebase_admin.messaging")
    messaging.Message = object
    messaging.Notification = object
    messaging.send = lambda *args, **kwargs: "stubbed"

    firebase_admin.credentials = credentials
    firebase_admin.messaging = messaging

    sys.modules["firebase_admin"] = firebase_admin
    sys.modules["firebase_admin.credentials"] = credentials
    sys.modules["firebase_admin.messaging"] = messaging


_stub_firebase()


@pytest.fixture
def real_role_check():
    """Ask for this to have accounts checked against the test's own database."""


@pytest.fixture(autouse=True)
def _trust_token_roles(request, monkeypatch):
    """Take a token at its word.

    The real check opens its own session through connect, which in most tests
    is not the database the test filled.
    """
    if "real_role_check" in request.fixturenames:
        return
    from utils import current_role

    monkeypatch.setattr(current_role, "stored_account", lambda user_id: current_role.Account("admin"))
