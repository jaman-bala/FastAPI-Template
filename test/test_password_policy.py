import pytest

from app.domain.exceptions import WeakPasswordError
from app.domain.password_policy import (
    COMMON_PASSWORDS,
    MIN_PASSWORD_LENGTH,
    ensure_password_allowed,
)

PHONE = "+996700000001"
EMAIL = "Aibek.Asanov@example.com"


@pytest.mark.parametrize(
    "password",
    [
        "correct-horse-battery-staple",
        "Длинный пароль 2026",
        "x" * 11 + "abcd",
        "a1b2c3d4e5f6",
        "996700000001a",
        "a" * 120 + "bcdefgh",
        "aibek.asanov@example",
        "aibek.asanov1",
    ],
)
def test_allowed(password: str) -> None:
    ensure_password_allowed(password, PHONE, EMAIL)


def test_without_phone_only_email_is_checked() -> None:
    ensure_password_allowed("996700000001", None, EMAIL)


@pytest.mark.parametrize(
    ("password", "phone", "fragment"),
    [
        ("short-pass1", PHONE, "at least 12"),
        ("abcde" * 26, PHONE, "at most 128"),
        ("abababababab", PHONE, "different characters"),
        ("            ", PHONE, "different characters"),
        ("Password1234", PHONE, "too common"),
        ("QWERTY123456", PHONE, "too common"),
        ("ЙЦУКЕНГШЩЗХЪ", PHONE, "too common"),
        ("996700000001", PHONE, "phone number"),
        ("+996700000001", PHONE, "phone number"),
        ("+996 700 000 001", PHONE, "phone number"),
        ("(996) 700-000-001", PHONE, "phone number"),
        # Номер без кода страны (здесь он длиннее 12 цифр)
        ("301234567890", "+49301234567890", "phone number"),
    ],
)
def test_rejected(password: str, phone: str, fragment: str) -> None:
    with pytest.raises(WeakPasswordError) as info:
        ensure_password_allowed(password, phone, None)
    assert fragment in info.value.message
    assert password not in info.value.message
    assert info.value.code == "weak_password"


@pytest.mark.parametrize(
    "password",
    ["aibek.asanov@example.com", "AIBEK.ASANOV@EXAMPLE.COM", "aibek.asanov", "Aibek.Asanov"],
)
@pytest.mark.parametrize("phone", [PHONE, None])
def test_email_or_its_local_part_rejected(password: str, phone: str | None) -> None:
    with pytest.raises(WeakPasswordError) as info:
        ensure_password_allowed(password, phone, EMAIL)
    assert "email" in info.value.message
    assert password not in info.value.message


def test_common_passwords_are_normalized() -> None:
    # Короче минимума записи бесполезны, в верхнем регистре не совпали бы с casefold()
    for password in COMMON_PASSWORDS:
        assert len(password) >= MIN_PASSWORD_LENGTH, password
        assert password == password.casefold(), password
