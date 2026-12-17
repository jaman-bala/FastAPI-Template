"""Сброс пароля кодом из SMS. Роутер подключается, только если OTP_PROVIDER != none."""

from typing import Any

from fastapi import APIRouter, Response, status

from app.api.dependencies import ClientIpDep, PasswordResetServiceDep, TaskRunnerDep
from app.schemas.errors import ErrorResponse
from app.schemas.password_reset import PasswordResetCodeRequest, PasswordResetConfirm

router = APIRouter(prefix="/auth/password", tags=["auth"])

_TOO_MANY: dict[str, Any] = {
    "model": ErrorResponse,
    "description": "Слишком много запросов",
    "headers": {
        "Retry-After": {
            "description": "Через сколько секунд можно повторить",
            "schema": {"type": "integer"},
        }
    },
}
_CODE_RESPONSES: dict[int | str, dict[str, Any]] = {429: _TOO_MANY}
_CONFIRM_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {
        "model": ErrorResponse,
        "description": "Код неверный, истёк, не запрашивался или попытки кончились (`invalid_otp`)",
    },
    422: {
        "description": "Ошибка валидации запроса (`validation_error`) или слабый пароль "
        "(`weak_password`, без `errors`)",
        "content": {
            "application/json": {
                "schema": {
                    "anyOf": [
                        {"$ref": "#/components/schemas/ValidationErrorResponse"},
                        {"$ref": "#/components/schemas/ErrorResponse"},
                    ]
                }
            }
        },
    },
    429: _TOO_MANY,
    503: {
        "model": ErrorResponse,
        "description": "БД или Redis недоступны (`service_unavailable`) "
        "или SMS-шлюз не ответил (`otp_unavailable`)",
    },
}


@router.post(
    "/code",
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
    responses=_CODE_RESPONSES,
)
async def request_code(
    body: PasswordResetCodeRequest,
    service: PasswordResetServiceDep,
    runner: TaskRunnerDep,
    client_ip: ClientIpDep,
) -> Response:
    """Отправляет код на номер, если он есть в базе. Ответ одинаковый для любого номера,
    сбой отправки виден только в логах."""
    if await service.request(body.phone, client_ip):
        runner.start("password_reset_code", service.send_code(body.phone))
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/confirm", status_code=status.HTTP_204_NO_CONTENT, responses=_CONFIRM_RESPONSES)
async def confirm(
    body: PasswordResetConfirm, service: PasswordResetServiceDep, client_ip: ClientIpDep
) -> None:
    """Задаёт новый пароль и завершает все сессии пользователя."""
    await service.confirm(body.phone, body.code, body.new_password.get_secret_value(), client_ip)
