from typing import Annotated

from pydantic import Field, StringConstraints

from app.schemas.base import RequestModel
from app.schemas.types import Password, Phone

OtpCode = Annotated[
    str,
    StringConstraints(min_length=4, max_length=12, pattern=r"^[!-~]+$"),
    Field(examples=["123456"]),
]


class PasswordResetCodeRequest(RequestModel):
    phone: Phone


class PasswordResetConfirm(RequestModel):
    phone: Phone
    code: OtpCode
    new_password: Password
