from typing import Any

from fastapi import APIRouter, Response, status

from app.api.dependencies import AuthServiceDep, ClientIpDep, PrincipalDep, SettingsDep
from app.core.config import Settings
from app.schemas.auth import LoginRequest, RefreshTokenRequest, TokenResponse
from app.schemas.errors import ErrorResponse
from app.services.auth_service import TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])

UNAUTHORIZED: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Неверные данные или токен"},
}
LOGIN_RESPONSES: dict[int | str, dict[str, Any]] = {
    **UNAUTHORIZED,
    429: {
        "model": ErrorResponse,
        "description": "Слишком много попыток",
        "headers": {
            "Retry-After": {
                "description": "Через сколько секунд можно повторить",
                "schema": {"type": "integer"},
            }
        },
    },
}


def _token_response(pair: TokenPair, settings: Settings, response: Response) -> TokenResponse:
    # Токены не должны оседать в кешах прокси и браузера
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/login", responses=LOGIN_RESPONSES)
async def login(
    body: LoginRequest,
    service: AuthServiceDep,
    settings: SettingsDep,
    client_ip: ClientIpDep,
    response: Response,
) -> TokenResponse:
    pair = await service.login(body.login, body.password.get_secret_value(), client_ip)
    return _token_response(pair, settings, response)


@router.post("/refresh", responses=UNAUTHORIZED)
async def refresh(
    body: RefreshTokenRequest, service: AuthServiceDep, settings: SettingsDep, response: Response
) -> TokenResponse:
    pair = await service.refresh(body.refresh_token)
    return _token_response(pair, settings, response)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshTokenRequest, service: AuthServiceDep) -> None:
    """Завершает сессию этого refresh token. Работает и с истёкшим access token."""
    await service.logout(body.refresh_token)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT, responses=UNAUTHORIZED)
async def logout_all(principal: PrincipalDep, service: AuthServiceDep) -> None:
    await service.logout_all(principal)
