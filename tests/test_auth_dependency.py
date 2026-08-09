import asyncio
from datetime import timedelta

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from utils.auth_dependency import get_current_user, require_admin, require_internal_key
from utils.jwt_utils import create_access_token


def bearer(token: str, scheme: str = "Bearer") -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme=scheme, credentials=token)


def resolve(credentials):
    return asyncio.run(get_current_user(credentials))


def test_valid_token_resolves_to_its_claims():
    token = create_access_token({"user_id": "user-1", "username": "ada", "role": "user"})

    claims = resolve(bearer(token))

    assert claims["user_id"] == "user-1"
    assert claims["username"] == "ada"


def test_scheme_is_matched_case_insensitively():
    token = create_access_token({"user_id": "user-1"})
    assert resolve(bearer(token, scheme="bearer"))["user_id"] == "user-1"


@pytest.mark.parametrize(
    "description,credentials_factory",
    [
        ("no Authorization header at all", lambda: None),
        (
            "wrong scheme",
            lambda: bearer(create_access_token({"user_id": "u"}), scheme="Basic"),
        ),
        ("not a token", lambda: bearer("not-a-jwt")),
        ("empty credentials", lambda: bearer("")),
        (
            "expired token",
            lambda: bearer(
                create_access_token({"user_id": "u"}, ttl=timedelta(seconds=-10))
            ),
        ),
        (
            "signed with the wrong secret",
            lambda: bearer(
                jwt.encode({"user_id": "u"}, "a-different-secret", algorithm="HS256")
            ),
        ),
        (
            "signed but carries no identity",
            lambda: bearer(create_access_token({"role": "admin"})),
        ),
        (
            "identity present but empty",
            lambda: bearer(create_access_token({"user_id": ""})),
        ),
    ],
)
def test_rejected_credentials(description, credentials_factory):
    with pytest.raises(HTTPException) as excinfo:
        resolve(credentials_factory())

    assert excinfo.value.status_code == 401, description


def test_unsigned_token_is_rejected():
    """The `alg: none` trick must not get past verification."""
    forged = jwt.encode({"user_id": "victim"}, key="", algorithm="none")

    with pytest.raises(HTTPException) as excinfo:
        resolve(bearer(forged))

    assert excinfo.value.status_code == 401


def test_internal_key_accepts_the_configured_value(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_KEY", "the-cron-secret")
    assert asyncio.run(require_internal_key("the-cron-secret")) is None


@pytest.mark.parametrize(
    "description,configured,provided,expected_status",
    [
        ("unset key fails closed", None, "anything", 503),
        ("empty key fails closed", "", "anything", 503),
        ("wrong key", "the-cron-secret", "guess", 403),
        ("no key supplied", "the-cron-secret", "", 403),
        ("prefix of the real key", "the-cron-secret", "the-cron", 403),
        ("case differs", "the-cron-secret", "The-Cron-Secret", 403),
    ],
)
def test_internal_key_rejections(monkeypatch, description, configured, provided, expected_status):
    if configured is None:
        monkeypatch.delenv("INTERNAL_API_KEY", raising=False)
    else:
        monkeypatch.setenv("INTERNAL_API_KEY", configured)

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_internal_key(provided))

    assert excinfo.value.status_code == expected_status, description


@pytest.mark.parametrize(
    "role,expected_status",
    [("admin", None), ("user", 403), ("", 403), (None, 403)],
)
def test_require_admin_enforces_the_role(role, expected_status):
    claims = {"user_id": "user-1"}
    if role is not None:
        claims["role"] = role
    credentials = bearer(create_access_token(claims))

    if expected_status is None:
        assert asyncio.run(require_admin(resolve(credentials)))["role"] == "admin"
    else:
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(require_admin(resolve(credentials)))
        assert excinfo.value.status_code == expected_status
