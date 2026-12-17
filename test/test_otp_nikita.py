"""NikitaOtpProvider против httpx.MockTransport с ответами из протокола Никиты."""

import asyncio
import json
import logging
import re
from collections.abc import Callable, Coroutine

import httpx
import pytest
from conftest import make_settings

from app.core.logging import configure_logging
from app.domain.exceptions import OtpDeliveryError
from app.infrastructure import otp_nikita
from app.infrastructure.otp_nikita import NikitaOtpProvider, create_nikita_client

API_KEY = "nikita-test-api-key-0123456789"
BASE_URL = "https://gateway.test"
PHONE = "+996700000401"
TOKEN = "provider-token-abcdef"
CODE = "482913"

Handler = Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]


class Gateway:
    """Записывает запросы и отвечает тем, что задал тест."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


def _provider(handler: Handler) -> NikitaOtpProvider:
    settings = make_settings(
        OTP_PROVIDER="nikita", NIKITA_API_KEY=API_KEY, NIKITA_BASE_URL=BASE_URL
    )
    return NikitaOtpProvider(create_nikita_client(settings, httpx.MockTransport(handler)))


def _json(body: object, status_code: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status_code, json=body)


async def test_send_request_shape_and_token() -> None:
    gateway = Gateway(_json({"token": TOKEN, "status": 0, "description": "Code Sent"}))
    provider = _provider(gateway)

    assert await provider.send(PHONE) == TOKEN
    assert await provider.send(PHONE) == TOKEN

    first, second = gateway.requests
    assert first.method == "POST"
    assert str(first.url) == f"{BASE_URL}/api/otp/send"
    assert first.headers["X-API-KEY"] == API_KEY
    assert first.headers["Content-Type"] == "application/json"
    body = json.loads(first.content)
    assert set(body) == {"transaction_id", "phone"}
    assert body["phone"] == "996700000401"
    assert re.fullmatch(r"[0-9a-f]{32}", body["transaction_id"])
    assert json.loads(second.content)["transaction_id"] != body["transaction_id"]


@pytest.mark.parametrize("status", [0, "0"])
async def test_verify_ok_with_number_or_string_status(status: int | str) -> None:
    gateway = Gateway(_json({"status": status, "description": "Code Valid"}))
    assert await _provider(gateway).verify(TOKEN, CODE) is True
    request = gateway.requests[0]
    assert str(request.url) == f"{BASE_URL}/api/otp/verify"
    assert request.headers["X-API-KEY"] == API_KEY
    assert json.loads(request.content) == {"token": TOKEN, "code": CODE}


@pytest.mark.parametrize("status", [12, 13, 14, "12", "13", "14"])
async def test_verify_rejected_code_is_false(status: int | str) -> None:
    gateway = Gateway(_json({"status": status, "description": "Invalid"}))
    assert await _provider(gateway).verify(TOKEN, CODE) is False


@pytest.mark.parametrize("status", [1, 2, 3, 4, 5, 7, 10, 12, 13, 14, 99, "4"])
async def test_send_error_status_raises(status: int | str) -> None:
    gateway = Gateway(_json({"token": TOKEN, "status": status, "description": "Error"}))
    with pytest.raises(OtpDeliveryError):
        await _provider(gateway).send(PHONE)
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("status", [1, 2, 3, 4, 5, 7, 10, 99, "2"])
async def test_verify_error_status_raises(status: int | str) -> None:
    gateway = Gateway(_json({"status": status, "description": "Error"}))
    with pytest.raises(OtpDeliveryError):
        await _provider(gateway).verify(TOKEN, CODE)
    assert len(gateway.requests) == 1


def _raise(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def respond(_: httpx.Request) -> httpx.Response:
        raise error

    return respond


BROKEN_RESPONSES: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "read_timeout": _raise(httpx.ReadTimeout("timed out")),
    "connect_error": _raise(httpx.ConnectError("refused")),
    "http_500": _json({"status": 0, "token": TOKEN}, status_code=500),
    "not_json": lambda _: httpx.Response(200, text="<html>bad gateway</html>"),
    "json_list": _json([0]),
    "missing_status": _json({"token": TOKEN}),
    "word_status": _json({"token": TOKEN, "status": "ok"}),
    "bool_status": _json({"token": TOKEN, "status": False}),
    "float_status": _json({"token": TOKEN, "status": 0.0}),
    "missing_token": _json({"status": 0, "description": "Code Sent"}),
    "empty_token": _json({"token": "", "status": 0}),
    "number_token": _json({"token": 123, "status": 0}),
    "redirect": lambda _: httpx.Response(302, headers={"Location": "https://evil.test/steal"}),
}


@pytest.mark.parametrize("name", BROKEN_RESPONSES)
async def test_send_failure_raises_once_without_retry(name: str) -> None:
    gateway = Gateway(BROKEN_RESPONSES[name])
    with pytest.raises(OtpDeliveryError):
        await _provider(gateway).send(PHONE)
    # Ни повтора, ни перехода по редиректу: SMS могла уйти, а ключ ушёл бы на чужой адрес
    assert len(gateway.requests) == 1
    assert gateway.requests[0].url.host == "gateway.test"


async def test_total_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otp_nikita, "TOTAL_TIMEOUT_SECONDS", 0.1)
    calls = 0

    async def slow(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(5)
        return httpx.Response(200, json={"status": 0})

    with pytest.raises(OtpDeliveryError):
        await _provider(slow).verify(TOKEN, CODE)
    assert calls == 1


@pytest.fixture
def _logging() -> None:
    # Как в test_user_service.py: события structlog попадают в caplog после настройки
    configure_logging("test")


@pytest.mark.usefixtures("_logging")
async def test_logs_have_no_secrets(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        ok = Gateway(_json({"token": TOKEN, "status": 0, "description": "Code Sent"}))
        await _provider(ok).send(PHONE)
        await _provider(Gateway(_json({"status": 0}))).verify(TOKEN, CODE)
        for status in (2, 4):
            failing = Gateway(_json({"token": TOKEN, "status": status, "description": "Denied"}))
            with pytest.raises(OtpDeliveryError):
                await _provider(failing).send(PHONE)
        with pytest.raises(OtpDeliveryError):
            await _provider(Gateway(_json({"status": 3}))).verify(TOKEN, CODE)

    events = [record.msg for record in caplog.records if isinstance(record.msg, dict)]
    failures = [event for event in events if event["event"] == "otp_gateway_failed"]
    assert [(event["operation"], event["status"]) for event in failures] == [
        ("send", 2),
        ("send", 4),
        ("verify", 3),
    ]
    assert failures[0]["description"] == "Denied"
    logged = caplog.text + repr([record.getMessage() for record in caplog.records]) + repr(events)
    for secret in (API_KEY, TOKEN, CODE, PHONE, PHONE.removeprefix("+")):
        assert secret not in logged
