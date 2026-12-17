import uuid
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from pydantic_core import PydanticCustomError

from app.domain.enums import UserRole
from app.schemas.base import RequestModel
from app.schemas.types import Email, Name, Password, Phone


class UserResponse(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, json_schema_serialization_defaults_required=True
    )

    id: uuid.UUID
    phone: str | None
    email: str | None
    first_name: str | None
    last_name: str | None
    middle_name: str | None
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime
    avatar_url: str | None = Field(
        default=None, description="Временная ссылка на аватар, меняется со временем"
    )


class ProfileUpdate(RequestModel):
    """Меняются только присланные поля; null очищает поле."""

    first_name: Name | None = None
    last_name: Name | None = None
    middle_name: Name | None = None


class UserUpdate(ProfileUpdate):
    phone: Phone | None = None
    email: Email | None = None


class UserCreate(RequestModel):
    phone: Phone | None = None
    email: Email | None = None
    password: Password
    role: UserRole = UserRole.USER
    first_name: Name | None = None
    last_name: Name | None = None
    middle_name: Name | None = None

    @model_validator(mode="after")
    def login_present(self) -> Self:
        if self.phone is None and self.email is None:
            raise PydanticCustomError("login_required", "Phone or email is required")
        return self


class PasswordChange(RequestModel):
    current_password: Password
    new_password: Password


class PasswordSet(RequestModel):
    password: Password


class StatusUpdate(RequestModel):
    is_active: StrictBool


class RoleUpdate(RequestModel):
    role: UserRole
