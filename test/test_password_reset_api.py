"""Сброс пароля по SMS: приложение с OTP_PROVIDER=console (код читается из Redis и из лога)."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator

import pytest
from conftest import USER_EMAIL, USER_PASSWORD, USER_PHONE, create_user, make_settings
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.exceptions import OtpDeliveryError
from app.domain.users import User
from app.infrastructure.otp_console import ConsoleOtpProvider
from app.services.password_reset_service import MIN_FAILED_CONFIRM_SECONDS

CODE_URL = "/api/v1/auth/password/code"
CONFIRM_URL = "/api/v1/auth/password/confirm"
LOGIN_URL = "/api/v1/auth/login"
REFRESH_URL = "/api/v1/auth/refresh"
UNKNOWN_PHONE = "+996700000699"
INACTIVE_PHONE = "+996700000602"
NEW_PASSWORD = "another-long-passphrase-42"
WEAK_PASSWORD = "short-pass1"


@pytest.fixture(scope="module")
async def otp_app(infrastructure: dict[str, str]) -> AsyncIterator[FastAPI]:
    from app.main import create_app

    application = create_app(make_settings(**infrastructure, OTP_PROVIDER="console"))
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def otp_client(
    otp_app: FastAPI, clean_db: None, clean_redis: None
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=otp_app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def _request_code(client: AsyncClient, phone: str = USER_PHONE) -> Response:
    return await client.post(CODE_URL, json={"phone": phone})


async def _confirm(
    client: AsyncClient, code: str, phone: str = USER_PHONE, password: str = NEW_PASSWORD
) -> Response:
    return await client.post(
        CONFIRM_URL, json={"phone": phone, "code": code, "new_password": password}
    )


async def _drain(app: FastAPI) -> None:
    # SMS уходит в фоне, после ответа
    await app.state.task_runner.wait(5)


async def _sent_code(app: FastAPI, phone: str = USER_PHONE) -> str:
    await _drain(app)
    token = await app.state.redis.hget(f"otp:password_reset:{phone}", "token")
    assert token, "code was not sent"
    code: str = await app.state.redis.get(f"otp_console:{token}")
    return code


async def _login(client: AsyncClient, password: str, login: str = USER_PHONE) -> Response:
    return await client.post(LOGIN_URL, json={"login": login, "password": password})


def _without_request_id(response: Response) -> dict[str, object]:
    body: dict[str, object] = response.json()
    assert body.pop("request_id") == response.headers["X-Request-ID"]
    return body


async def test_endpoints_absent_when_otp_disabled(client: AsyncClient) -> None:
    assert (await client.post(CODE_URL, json={"phone": USER_PHONE})).status_code == 404
    confirm = await client.post(
        CONFIRM_URL, json={"phone": USER_PHONE, "code": "123456", "new_password": NEW_PASSWORD}
    )
    assert confirm.status_code == 404
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert not any("/password/" in path for path in paths if path.startswith("/api/v1/auth"))


async def test_endpoints_documented_when_otp_enabled(otp_client: AsyncClient) -> None:
    paths = (await otp_client.get("/openapi.json")).json()["paths"]
    assert set(paths[CODE_URL]["post"]["responses"]) >= {"202", "422", "429", "503"}
    assert set(paths[CONFIRM_URL]["post"]["responses"]) >= {"204", "400", "422", "429", "503"}


async def test_full_flow(otp_client: AsyncClient, otp_app: FastAPI, user: User) -> None:
    tokens = (await _login(otp_client, USER_PASSWORD)).json()

    response = await _request_code(otp_client)
    assert response.status_code == 202
    assert response.content == b""
    code = await _sent_code(otp_app)

    assert (await _confirm(otp_client, code)).status_code == 204
    # Все сессии завершены, старый пароль не подходит
    refresh = await otp_client.post(REFRESH_URL, json={"refresh_token": tokens["refresh_token"]})
    assert refresh.status_code == 401
    assert (await _login(otp_client, USER_PASSWORD)).status_code == 401
    assert (await _login(otp_client, NEW_PASSWORD)).status_code == 200
    # Код одноразовый
    reused = await _confirm(otp_client, code, password="yet-another-passphrase-7")
    assert reused.status_code == 400


async def test_known_unknown_inactive_phones_look_the_same(
    otp_client: AsyncClient,
    otp_app: FastAPI,
    user: User,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await create_user(session_factory, INACTIVE_PHONE, user.hashed_password, is_active=False)
    phones = (USER_PHONE, UNKNOWN_PHONE, INACTIVE_PHONE)
    responses = [await _request_code(otp_client, phone) for phone in phones]
    for response in responses:
        assert response.status_code == 202
        assert response.content == b""
    header_names = [set(response.headers) - {"x-request-id"} for response in responses]
    assert header_names[0] == header_names[1] == header_names[2]

    await _drain(otp_app)
    redis = otp_app.state.redis
    assert await redis.exists(f"otp:password_reset:{USER_PHONE}") == 1
    assert await redis.exists(f"otp:password_reset:{UNKNOWN_PHONE}") == 0
    assert await redis.exists(f"otp:password_reset:{INACTIVE_PHONE}") == 0


async def test_wrong_code_and_unknown_phone_look_the_same(
    otp_client: AsyncClient, otp_app: FastAPI, user: User
) -> None:
    code = await _request_and_get_code(otp_client, otp_app)
    wrong_code = "000000" if code != "000000" else "111111"

    started = time.monotonic()
    wrong = await _confirm(otp_client, wrong_code)
    wrong_elapsed = time.monotonic() - started
    started = time.monotonic()
    unknown = await _confirm(otp_client, code, phone=UNKNOWN_PHONE)
    unknown_elapsed = time.monotonic() - started

    assert wrong.status_code == unknown.status_code == 400
    assert _without_request_id(wrong) == _without_request_id(unknown)
    assert wrong.json()["code"] == "invalid_otp"
    # Время не выдаёт, отправлялся ли код
    assert wrong_elapsed >= MIN_FAILED_CONFIRM_SECONDS * 0.95
    assert unknown_elapsed >= MIN_FAILED_CONFIRM_SECONDS * 0.95


async def _request_and_get_code(client: AsyncClient, app: FastAPI) -> str:
    assert (await _request_code(client)).status_code == 202
    return await _sent_code(app)


async def test_weak_password_does_not_burn_code(
    otp_client: AsyncClient, otp_app: FastAPI, user: User
) -> None:
    code = await _request_and_get_code(otp_client, otp_app)
    weak = await _confirm(otp_client, code, password=WEAK_PASSWORD)
    assert weak.status_code == 422
    assert weak.json()["code"] == "weak_password"
    attempts = await otp_app.state.redis.hget(f"otp:password_reset:{USER_PHONE}", "attempts")
    assert attempts == "0"
    assert (await _confirm(otp_client, code)).status_code == 204


async def test_inactive_user_cannot_reset(
    otp_client: AsyncClient, otp_app: FastAPI, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await create_user(session_factory, INACTIVE_PHONE, "x", is_active=False)
    # Код на такой номер не отправляется, подобрать его нечего
    assert (await _request_code(otp_client, INACTIVE_PHONE)).status_code == 202
    await _drain(otp_app)
    assert (await _confirm(otp_client, "123456", phone=INACTIVE_PHONE)).status_code == 400


async def test_reset_unlocks_login(otp_client: AsyncClient, otp_app: FastAPI, user: User) -> None:
    for _ in range(10):
        assert (await _login(otp_client, "wrong-password")).status_code == 401
    assert (await _login(otp_client, "wrong-password")).status_code == 429

    code = await _request_and_get_code(otp_client, otp_app)
    assert (await _confirm(otp_client, code)).status_code == 204
    assert (await _login(otp_client, NEW_PASSWORD)).status_code == 200


async def test_reset_unlocks_login_by_phone_and_email(
    otp_client: AsyncClient,
    otp_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
    password_hash: str,
) -> None:
    await create_user(session_factory, USER_PHONE, password_hash, email=USER_EMAIL)
    for login in (USER_PHONE, USER_EMAIL):
        for _ in range(10):
            assert (await _login(otp_client, "wrong-password", login)).status_code == 401
        assert (await _login(otp_client, "wrong-password", login)).status_code == 429

    code = await _request_and_get_code(otp_client, otp_app)
    assert (await _confirm(otp_client, code)).status_code == 204
    assert (await _login(otp_client, NEW_PASSWORD, USER_PHONE)).status_code == 200
    assert (await _login(otp_client, NEW_PASSWORD, USER_EMAIL)).status_code == 200


async def test_password_equal_to_email_is_weak(
    otp_client: AsyncClient,
    otp_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
    password_hash: str,
) -> None:
    email = "reset.person.name@example.com"
    await create_user(session_factory, USER_PHONE, password_hash, email=email)
    code = await _request_and_get_code(otp_client, otp_app)

    response = await _confirm(otp_client, code, password=email.upper())

    assert response.status_code == 422
    assert response.json()["code"] == "weak_password"
    assert (await _login(otp_client, USER_PASSWORD)).status_code == 200


@pytest.mark.parametrize("phone", [USER_PHONE, UNKNOWN_PHONE])
async def test_cooldown_same_for_any_phone(otp_client: AsyncClient, user: User, phone: str) -> None:
    assert (await _request_code(otp_client, phone)).status_code == 202
    limited = await _request_code(otp_client, phone)
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    assert 1 <= int(limited.headers["Retry-After"]) <= 60


async def test_ip_limit(otp_client: AsyncClient) -> None:
    # Лимит по умолчанию: 50 запросов с IP за окно, на разные номера
    for number in range(50):
        response = await _request_code(otp_client, f"+99670000{number:04d}")
        assert response.status_code == 202, response.text
    limited = await _request_code(otp_client, "+996700009999")
    assert limited.status_code == 429


@pytest.fixture
def _logging() -> None:
    # Как в test_user_service.py: события structlog попадают в caplog после настройки
    from app.core.logging import configure_logging

    configure_logging("test")


@pytest.mark.usefixtures("_logging")
async def test_console_logs_masked_phone_and_code(
    otp_client: AsyncClient, otp_app: FastAPI, user: User, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        code = await _request_and_get_code(otp_client, otp_app)
    events = [record.msg for record in caplog.records if isinstance(record.msg, dict)]
    sent = [event for event in events if event["event"] == "otp_console_code"]
    assert len(sent) == 1
    assert sent[0]["code"] == code
    assert sent[0]["phone"] == "+996*******01"
    assert USER_PHONE not in repr(events)


@pytest.mark.usefixtures("_logging")
async def test_gateway_failure_still_accepted_and_logged(
    otp_client: AsyncClient,
    otp_app: FastAPI,
    user: User,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_send(self: ConsoleOtpProvider, phone: str) -> str:
        raise OtpDeliveryError("SMS service is temporarily unavailable")

    monkeypatch.setattr(ConsoleOtpProvider, "send", failing_send)
    with caplog.at_level(logging.INFO):
        response = await _request_code(otp_client)
        await _drain(otp_app)
    assert response.status_code == 202
    events = [record.msg for record in caplog.records if isinstance(record.msg, dict)]
    assert any(event["event"] == "background_task_failed" for event in events)
    assert await otp_app.state.redis.exists(f"otp:password_reset:{USER_PHONE}") == 0


async def test_gateway_failure_on_confirm_is_503(
    otp_client: AsyncClient, otp_app: FastAPI, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = await _request_and_get_code(otp_client, otp_app)

    async def failing_verify(self: ConsoleOtpProvider, token: str, code: str) -> bool:
        raise OtpDeliveryError("SMS service is temporarily unavailable")

    monkeypatch.setattr(ConsoleOtpProvider, "verify", failing_verify)
    response = await _confirm(otp_client, code)
    assert response.status_code == 503
    assert response.json()["code"] == "otp_unavailable"


@pytest.mark.parametrize("code", ["123", "1234567890123", "12 34", "１２３４", "12\n34"])
async def test_invalid_code_format(otp_client: AsyncClient, code: str) -> None:
    response = await _confirm(otp_client, code)
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", "code"]
    assert NEW_PASSWORD not in response.text


async def test_parallel_correct_codes_single_reset(
    otp_client: AsyncClient, otp_app: FastAPI, user: User
) -> None:
    code = await _request_and_get_code(otp_client, otp_app)
    responses = await asyncio.gather(*(_confirm(otp_client, code) for _ in range(5)))
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [204, 400, 400, 400, 400]
