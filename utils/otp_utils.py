"""Single-use reset codes stored in the ``users.password`` column.

The reset flow has no columns of its own yet, because no migration tooling is
committed to the repository, so a reset code has to share the column that holds
the bcrypt password hash. Encoding it behind an explicit ``otp$`` sentinel keeps
the two kinds of value distinguishable, which buys three things:

* ``UserModel.verify_password`` can refuse to treat a pending reset code as a
  password, so a code can never be used to log in;
* the code is stored as a keyed digest, so reading the database does not reveal
  it;
* the expiry travels inside the value, so a stale code stops working without a
  scheduled job to clear it.

Once Alembic is wired up, move this to dedicated ``otp_hash`` and
``otp_expires_at`` columns and drop the sentinel encoding.
"""

import hashlib
import hmac
import os
import secrets
import time

_PREFIX = "otp$"
_VERSION = "1"

DEFAULT_TTL_SECONDS = 600


def _secret() -> bytes:
    secret = os.getenv("ACCESS_SECRET")
    if not secret:
        raise RuntimeError(
            "ACCESS_SECRET is not configured; cannot issue or verify reset codes."
        )
    return secret.encode("utf-8")


def generate_otp() -> str:
    """Return a cryptographically random six-digit reset code."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _digest(expires_at: int, otp: str) -> str:
    payload = f"{_VERSION}:{expires_at}:{otp}".encode("utf-8")
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()


def issue_otp_token(
    otp: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: float | None = None,
) -> str:
    """Encode ``otp`` for storage. The plaintext code is never persisted."""
    issued_at = time.time() if now is None else now
    expires_at = int(issued_at + ttl_seconds)
    return f"{_PREFIX}{_VERSION}${expires_at}${_digest(expires_at, otp)}"


def is_otp_token(stored: str | None) -> bool:
    """True when the stored value is a pending reset code, not a password hash."""
    return bool(stored) and stored.startswith(_PREFIX)


def verify_otp_token(stored: str | None, otp: str, now: float | None = None) -> bool:
    """Check ``otp`` against a stored token, rejecting expired and malformed values."""
    if not is_otp_token(stored):
        return False

    try:
        _, version, expires_raw, digest = stored.split("$", 3)
        expires_at = int(expires_raw)
    except ValueError:
        return False

    if version != _VERSION:
        return False

    if (time.time() if now is None else now) > expires_at:
        return False

    return hmac.compare_digest(digest, _digest(expires_at, otp))
