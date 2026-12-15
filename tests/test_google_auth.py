import pytest

from utils.google_auth import allowed_audiences, verify_google_id_token

CLIENT_ID = "111-android.apps.googleusercontent.com"
OTHER_CLIENT_ID = "222-ios.apps.googleusercontent.com"


def valid_claims(**overrides) -> dict:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-user-1",
        "email": "ada@example.com",
        "email_verified": True,
        "name": "Ada",
    }
    claims.update(overrides)
    return claims


def verifier_returning(claims):
    return lambda token: claims


def verifier_raising(exc):
    def _verify(token):
        raise exc

    return _verify


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, []),
        ("", []),
        ("   ", []),
        (CLIENT_ID, [CLIENT_ID]),
        (f"{CLIENT_ID},{OTHER_CLIENT_ID}", [CLIENT_ID, OTHER_CLIENT_ID]),
        (f" {CLIENT_ID} , {OTHER_CLIENT_ID} ", [CLIENT_ID, OTHER_CLIENT_ID]),
        (f"{CLIENT_ID},,{OTHER_CLIENT_ID}", [CLIENT_ID, OTHER_CLIENT_ID]),
    ],
)
def test_audience_allowlist_parsing(raw, expected):
    assert allowed_audiences(raw) == expected


def test_accepts_a_correctly_signed_token(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)

    result = verify_google_id_token("token", verifier=verifier_returning(valid_claims()))

    assert result["status"] == "success"
    assert result["data"]["email"] == "ada@example.com"


def test_accepts_any_configured_client_id(monkeypatch):
    """Android, iOS and web builds present different audiences."""
    monkeypatch.setenv("GOOGLE_CLIENT_ID", f"{CLIENT_ID},{OTHER_CLIENT_ID}")

    result = verify_google_id_token(
        "token", verifier=verifier_returning(valid_claims(aud=OTHER_CLIENT_ID))
    )

    assert result["status"] == "success"


@pytest.mark.parametrize(
    "description,claims",
    [
        ("audience belongs to another application", valid_claims(aud="999-attacker.apps.googleusercontent.com")),
        ("no audience at all", valid_claims(aud=None)),
        ("issuer is not Google", valid_claims(iss="accounts.evil.example")),
        ("issuer omitted", valid_claims(iss=None)),
        ("email is not verified", valid_claims(email_verified=False)),
        ("email verification claim absent", {k: v for k, v in valid_claims().items() if k != "email_verified"}),
    ],
)
def test_rejects_bad_claims(monkeypatch, description, claims):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)

    result = verify_google_id_token("token", verifier=verifier_returning(claims))

    assert result["status"] == "error", description


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("Token expired"),
        ValueError("Wrong number of segments"),
        RuntimeError("certificate fetch failed"),
    ],
)
def test_rejects_when_the_library_refuses_the_token(monkeypatch, exc):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)

    result = verify_google_id_token("token", verifier=verifier_raising(exc))

    assert result["status"] == "error"
    assert result["message"] == "Invalid Google token"


def test_refuses_to_run_without_configuration(monkeypatch):
    """No client ID means no audience check is possible, so accept nothing."""
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)

    result = verify_google_id_token("token", verifier=verifier_returning(valid_claims()))

    assert result["status"] == "error"
    assert "not configured" in result["message"]


def test_error_messages_never_leak_exception_detail(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)

    result = verify_google_id_token(
        "token", verifier=verifier_raising(ValueError("secret internal detail"))
    )

    assert "secret internal detail" not in result["message"]
