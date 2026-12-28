# Modified by the Gradus project, 2026.
"""Account creation accepts plain usernames as well as email addresses."""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from deeptutor.api.routers.auth import RegisterRequest

# ---------------------------------------------------------------------------
# RegisterRequest.username — the real validator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "username",
    [
        "admin@admin.com",  # standard email
        "user.name@sub.example.co",  # email with dotted local/sub-domain
        "admin",  # bare username (SQLite/JSON mode) — the regression guard
        "john_doe",
        "user.name",
        "a-b-c",
        "abc",  # minimum length (3)
        "x" * 64,  # maximum length (64)
    ],
)
def test_register_accepts_email_or_plain_username(username: str) -> None:
    assert RegisterRequest(username=username, password="password1234").username == username


@pytest.mark.parametrize(
    "username",
    [
        "",  # empty
        "   ",  # whitespace only
        "ab",  # too short for a plain username and not an email
        "x" * 65,  # too long
        "has space",  # spaces allowed in neither form
        "@nodomain",  # has '@' but is not a valid email
        "bad@",  # malformed email, '@' disqualifies it as a plain username
        "no-at-but-bad!",  # '!' is outside the plain-username charset
    ],
)
def test_register_rejects_invalid_username(username: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(username=username, password="password1234")


def test_register_username_is_trimmed() -> None:
    assert RegisterRequest(username="  admin  ", password="password1234").username == "admin"


@pytest.mark.parametrize("password", ["", "short", "1234567"])  # all < 8 chars
def test_register_rejects_short_password(password: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(username="admin", password=password)


def test_register_accepts_eight_char_password() -> None:
    assert RegisterRequest(username="admin", password="12345678").password == "12345678"


# ---------------------------------------------------------------------------
# CJK usernames — staff rosters use real names, not transliterations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("username", ["于冬阳", "李雷", "欧阳娜娜"])
def test_register_accepts_chinese_username(username: str) -> None:
    assert RegisterRequest(username=username, password="password1234").username == username


@pytest.mark.parametrize("username", ["张", "于冬阳!", "李 雷"])
def test_register_rejects_malformed_chinese_username(username: str) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(username=username, password="password1234")
