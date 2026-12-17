"""Требования к новому паролю. Единственное место политики: схемы ограничивают только длину."""

import phonenumbers

from app.domain.exceptions import WeakPasswordError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
MIN_DISTINCT_CHARACTERS = 5

# Небольшой список частых паролей от 12 символов (короче отсекает длина). Это не база утечек:
# защищает только от самых очевидных вариантов
COMMON_PASSWORDS = frozenset(
    {
        "123456789012",
        "1234567890123",
        "12345678901234",
        "123456789123",
        "123456789abc",
        "1234567890qwerty",
        "1234qwerasdf",
        "1234qwerasdfzxcv",
        "123qweasdzxc",
        "987654321098",
        "098765432109",
        "abcdefghijkl",
        "abcdefghijklmnop",
        "abcdefgh1234",
        "abcd12345678",
        "abc123abc123",
        "qwerty123456",
        "qwerty1234567",
        "qwerty123456789",
        "qwertyqwerty",
        "qwertyuiop12",
        "qwertyuiop123",
        "qwertyuiopasdfghjkl",
        "qwertyuiopasdfghjklzxcvbnm",
        "qweasdzxc123",
        "1qaz2wsx3edc",
        "1qaz2wsx3edc4rfv",
        "qazwsxedcrfv",
        "zaq12wsxcde3",
        "1q2w3e4r5t6y",
        "1q2w3e4r5t6y7u8i",
        "q1w2e3r4t5y6",
        "zxcvbnm12345",
        "asdfghjkl123",
        "password1234",
        "password12345",
        "password123456",
        "password123!",
        "password1234!",
        "passwordpassword",
        "p@ssword1234",
        "p@ssw0rd1234",
        "iloveyou1234",
        "iloveyouiloveyou",
        "letmein12345",
        "welcome12345",
        "welcome123456",
        "administrator",
        "administrator1",
        "admin1234567",
        "changeme1234",
        "trustno1trustno1",
        "football1234",
        "superman1234",
        "sunshine1234",
        "princess1234",
        "йцукенгшщзхъ",
        "пароль123456",
    }
)

# Разделители, с которыми пишут номер: "+996 700-000-001", "(996) 700 000 001"
_PHONE_SEPARATORS = str.maketrans("", "", "+ -().")


def ensure_password_allowed(password: str, phone: str | None, email: str | None) -> None:
    """phone в E.164. Сообщение говорит, что не так, но не содержит сам пароль."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at most {MAX_PASSWORD_LENGTH} characters long")
    if len(set(password)) < MIN_DISTINCT_CHARACTERS:
        raise WeakPasswordError(
            f"Password must contain at least {MIN_DISTINCT_CHARACTERS} different characters"
        )
    if password.casefold() in COMMON_PASSWORDS:
        raise WeakPasswordError("Password is too common")
    if phone is not None and _is_phone(password, phone):
        raise WeakPasswordError("Password must not be the phone number")
    if email is not None and _is_email(password, email):
        raise WeakPasswordError("Password must not be the email or its part before @")


def _is_phone(password: str, phone: str) -> bool:
    candidate = password.translate(_PHONE_SEPARATORS)
    # isascii: isdigit пропускает и "²", и арабские цифры
    if not (candidate.isascii() and candidate.isdigit()):
        return False
    number = phonenumbers.parse(phone, None)
    return candidate in {phone.removeprefix("+"), str(number.national_number)}


def _is_email(password: str, email: str) -> bool:
    candidate = password.casefold()
    return candidate in {email.casefold(), email.rsplit("@", 1)[0].casefold()}
