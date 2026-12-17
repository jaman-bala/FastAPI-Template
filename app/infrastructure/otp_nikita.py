"""OTP через smspro.nikita.kg. Код создаёт, отправляет и проверяет сама Никита; длина кода,
срок жизни и текст SMS задаются в её кабинете."""

import asyncio
import uuid
from typing import Any, NoReturn

import httpx
import structlog

from app.core.config import Settings
from app.domain.exceptions import OtpDeliveryError

logger = structlog.get_logger(__name__)

TOTAL_TIMEOUT_SECONDS = 10
STATUS_OK = 0
# 12 неверный токен, 13 время вышло, 14 неверный код
STATUSES_CODE_REJECTED = frozenset({12, 13, 14})
OTP_UNAVAILABLE_MESSAGE = "SMS service is temporarily unavailable"
_MAX_DESCRIPTION_LENGTH = 200


def create_nikita_client(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """transport — только для тестов."""
    if settings.NIKITA_API_KEY is None:
        raise ValueError("NIKITA_API_KEY is not set")
    return httpx.AsyncClient(
        base_url=settings.NIKITA_BASE_URL,
        headers={"X-API-KEY": settings.NIKITA_API_KEY.get_secret_value()},
        timeout=httpx.Timeout(TOTAL_TIMEOUT_SECONDS, connect=3),
        follow_redirects=False,
        transport=transport,
    )


class NikitaOtpProvider:
    """Без автоматических повторов: SMS могла уйти, а каждая отправка стоит денег."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def send(self, phone: str) -> str:
        payload = {"transaction_id": uuid.uuid4().hex, "phone": phone.removeprefix("+")}
        status, body = await self._post("send", "/api/otp/send", payload)
        token = body.get("token")
        if status != STATUS_OK:
            _fail("send", status=status, description=body.get("description"))
        if not isinstance(token, str) or not token:
            _fail("send", status=status, error="missing_token")
        return token

    async def verify(self, token: str, code: str) -> bool:
        status, body = await self._post("verify", "/api/otp/verify", {"token": token, "code": code})
        if status == STATUS_OK:
            return True
        if status in STATUSES_CODE_REJECTED:
            return False
        _fail("verify", status=status, description=body.get("description"))

    async def _post(
        self, operation: str, path: str, payload: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
                response = await self._client.post(path, json=payload)
        except (httpx.HTTPError, TimeoutError) as exc:
            _fail(operation, error=type(exc).__name__)
        if response.status_code != 200:
            _fail(operation, http_status=response.status_code)
        try:
            body = response.json()
        except ValueError:
            _fail(operation, error="invalid_json")
        if not isinstance(body, dict):
            _fail(operation, error="unexpected_body")
        status = _parse_status(body.get("status"))
        if status is None:
            _fail(operation, error="invalid_status")
        return status, body


def _parse_status(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def _fail(operation: str, **details: object) -> NoReturn:
    description = details.get("description")
    if description is not None:
        details["description"] = str(description)[:_MAX_DESCRIPTION_LENGTH]
    logger.error("otp_gateway_failed", operation=operation, **details)
    raise OtpDeliveryError(OTP_UNAVAILABLE_MESSAGE) from None
