import pytest

from utils.otp_utils import (
    DEFAULT_TTL_SECONDS,
    generate_otp,
    is_otp_token,
    issue_otp_token,
    verify_otp_token,
)

NOW = 1_000_000.0


def test_generated_code_is_six_digits():
    for _ in range(200):
        otp = generate_otp()
        assert len(otp) == 6
        assert otp.isdigit()


def test_stored_token_never_contains_the_code():
    token = issue_otp_token("123456", now=NOW)
    assert "123456" not in token


def test_round_trip_within_the_window():
    token = issue_otp_token("123456", now=NOW)
    assert verify_otp_token(token, "123456", now=NOW + 60) is True


@pytest.mark.parametrize(
    "description,stored,supplied,at,expected",
    [
        (
            "correct code just before expiry",
            issue_otp_token("123456", now=NOW),
            "123456",
            NOW + DEFAULT_TTL_SECONDS - 1,
            True,
        ),
        (
            "correct code one second after expiry",
            issue_otp_token("123456", now=NOW),
            "123456",
            NOW + DEFAULT_TTL_SECONDS + 1,
            False,
        ),
        (
            "wrong code",
            issue_otp_token("123456", now=NOW),
            "654321",
            NOW + 60,
            False,
        ),
        (
            "empty code",
            issue_otp_token("123456", now=NOW),
            "",
            NOW + 60,
            False,
        ),
        (
            "a bcrypt password hash is not a reset code",
            "$2b$12$abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQR",
            "123456",
            NOW,
            False,
        ),
        ("no stored value", None, "123456", NOW, False),
        ("empty stored value", "", "123456", NOW, False),
        ("malformed token", "otp$nonsense", "123456", NOW, False),
        ("non-numeric expiry", "otp$1$later$deadbeef", "123456", NOW, False),
        ("unknown token version", "otp$9$99999999999$deadbeef", "123456", NOW, False),
    ],
)
def test_verification_cases(description, stored, supplied, at, expected):
    assert verify_otp_token(stored, supplied, now=at) is expected, description


@pytest.mark.parametrize(
    "value,expected",
    [
        (issue_otp_token("123456", now=NOW), True),
        ("$2b$12$abcdefghijklmnopqrstuvwxyz012345", False),
        ("", False),
        (None, False),
    ],
)
def test_is_otp_token_distinguishes_codes_from_hashes(value, expected):
    assert is_otp_token(value) is expected


def test_two_tokens_for_the_same_code_differ_by_expiry():
    first = issue_otp_token("123456", now=NOW)
    second = issue_otp_token("123456", now=NOW + 30)
    assert first != second
