from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import RequestModel
from app.schemas.types import Login, Password


class LoginRequest(RequestModel):
    login: Login
    password: Password


class RefreshTokenRequest(RequestModel):
    refresh_token: str = Field(max_length=4096)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    expires_in: int = Field(description="Срок жизни access token, с")
