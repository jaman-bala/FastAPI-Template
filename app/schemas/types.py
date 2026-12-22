import unicodedata
from typing import Annotated

from pydantic import (
    AfterValidator,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
)
from pydantic_core import PydanticCustomError

from app.domain.login import is_email_login
from app.domain.password_policy import MAX_PASSWORD_LENGTH
from app.domain.phone import normalize_phone


def _validate_phone(value: str) -> str:
    try:
        return normalize_phone(value)
    except ValueError as exc:
        raise PydanticCustomError("invalid_phone", str(exc)) from None


# max_length проверяется до разбора номера: длинная строка не доходит до phonenumbers
Phone = Annotated[
    str,
    Field(max_length=32, examples=["+996500500500"]),
    AfterValidator(_validate_phone),
]


def _reject_control_characters(value: str) -> str:
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in value):
        raise PydanticCustomError("control_characters", "Must not contain control characters")
    return value


Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_reject_control_characters),
    Field(examples=["Айбек"]),
]


def _lower(value: str) -> str:
    return value.lower()


Email = Annotated[
    EmailStr,
    Field(max_length=254, examples=["user@example.com"]),
    AfterValidator(_lower),
]

_EMAIL = TypeAdapter(Email)
INVALID_LOGIN_MESSAGE = (
    "Invalid login, use a phone number in international format (+<country><number>) or an email"
)


def _validate_login(value: str) -> str:
    try:
        if is_email_login(value):
            return _EMAIL.validate_python(value)
        return normalize_phone(value)
    except ValueError:
        raise PydanticCustomError("invalid_login", INVALID_LOGIN_MESSAGE) from None


Login = Annotated[
    str,
    Field(max_length=254, examples=["+996500500500", "user@example.com"]),
    AfterValidator(_validate_login),
]


def _reject_unencodable(value: SecretStr) -> SecretStr:
    try:
        value.get_secret_value().encode()
    except UnicodeEncodeError:
        raise PydanticCustomError(
            "string_unicode",
            "Input should be a valid string, unable to parse raw data as a unicode string",
        ) from None
    return value


Password = Annotated[
    SecretStr,
    Field(min_length=1, max_length=MAX_PASSWORD_LENGTH),
    AfterValidator(_reject_unencodable),
]
