import logging
from collections.abc import AsyncIterator
from typing import Annotated

import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
from pydantic import AfterValidator, BaseModel

from app.domain.exceptions import (
    AlreadyExistsError,
    AppError,
    AuthenticationError,
    InvalidCredentialsError,
    NotFoundError,
    PermissionDeniedError,
)

SUBMITTED_PASSWORD = "my-very-secret-password"
INTERNAL_DETAIL = "internal-detail-db-host-10.0.0.5"
ORIGIN = "http://localhost:5173"


class UserNotFoundError(NotFoundError):
    code = "user_not_found"


class LoginBody(BaseModel):
    phone: str
    password: int


def _even(value: int) -> int:
    if value % 2:
        raise ValueError("Must be even")
    return value


class EvenBody(BaseModel):
    number: Annotated[int, AfterValidator(_even)]


router = APIRouter(prefix="/_test/errors")


@router.get("/not-found")
async def raise_not_found() -> None:
    raise NotFoundError("Thing not found")


@router.get("/subclass")
async def raise_subclass() -> None:
    raise UserNotFoundError("User not found")


@router.get("/exists")
async def raise_exists() -> None:
    raise AlreadyExistsError("Already exists")


@router.get("/auth")
async def raise_auth() -> None:
    raise AuthenticationError("Not authenticated")


@router.get("/credentials")
async def raise_credentials() -> None:
    raise InvalidCredentialsError("Invalid credentials")


@router.get("/forbidden")
async def raise_forbidden() -> None:
    raise PermissionDeniedError("Forbidden")


@router.get("/app")
async def raise_app() -> None:
    raise AppError("Bad request")


@router.get("/http")
async def raise_http() -> None:
    raise HTTPException(status_code=429, detail="Too many", headers={"Retry-After": "7"})


@router.post("/validation")
async def validate(body: LoginBody) -> None:
    return None


@router.post("/even")
async def even(body: EvenBody) -> None:
    return None


@router.get("/crash")
async def crash() -> None:
    raise RuntimeError(INTERNAL_DETAIL)


@router.get("/crash-mid-stream")
async def crash_mid_stream() -> StreamingResponse:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError(INTERNAL_DETAIL)

    return StreamingResponse(chunks())


@pytest.fixture(scope="module", autouse=True)
def _routes(app: FastAPI) -> None:
    app.include_router(router)


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/not-found", 404, "not_found"),
        ("/subclass", 404, "user_not_found"),
        ("/exists", 409, "already_exists"),
        ("/auth", 401, "authentication_failed"),
        ("/credentials", 401, "invalid_credentials"),
        ("/forbidden", 403, "permission_denied"),
        ("/app", 400, "app_error"),
    ],
)
async def test_domain_error_mapping(client: AsyncClient, path: str, status: int, code: str) -> None:
    response = await client.get(f"/_test/errors{path}")
    assert response.status_code == status
    body = response.json()
    assert body["code"] == code
    assert isinstance(body["detail"], str)
    assert body["request_id"] == response.headers["X-Request-ID"]


async def test_authentication_error_has_www_authenticate(client: AsyncClient) -> None:
    response = await client.get("/_test/errors/auth")
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_http_exception_keeps_format_and_headers(client: AsyncClient) -> None:
    response = await client.get("/_test/errors/http")
    assert response.status_code == 429
    assert response.json() == {
        "detail": "Too many",
        "code": "too_many_requests",
        "request_id": response.headers["X-Request-ID"],
    }
    assert response.headers["Retry-After"] == "7"


async def test_retry_after_exposed_to_browser(client: AsyncClient) -> None:
    response = await client.get("/_test/errors/http", headers={"Origin": ORIGIN})
    exposed = response.headers["Access-Control-Expose-Headers"].lower()
    assert "retry-after" in exposed
    assert "x-request-id" in exposed


async def test_unknown_path_uses_same_format(client: AsyncClient) -> None:
    response = await client.get("/no-such-path")
    assert response.status_code == 404
    assert response.json() == {
        "detail": "Not Found",
        "code": "not_found",
        "request_id": response.headers["X-Request-ID"],
    }


async def test_wrong_method_has_own_code(client: AsyncClient) -> None:
    response = await client.get("/api/v1/auth/login")
    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert response.headers["Allow"] == "POST"


async def test_validation_error_does_not_echo_input(client: AsyncClient) -> None:
    response = await client.post(
        "/_test/errors/validation", json={"phone": "+996700000000", "password": SUBMITTED_PASSWORD}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert SUBMITTED_PASSWORD not in response.text
    for error in body["errors"]:
        assert set(error) == {"loc", "msg", "type"}
    assert body["errors"][0]["loc"] == ["body", "password"]
    assert body["request_id"] == response.headers["X-Request-ID"]


async def test_validation_message_has_no_pydantic_prefix(client: AsyncClient) -> None:
    response = await client.post("/_test/errors/even", json={"number": 3})
    assert response.status_code == 422
    assert response.json()["errors"][0]["msg"] == "Must be even"


async def test_unhandled_error_leaks_nothing(client: AsyncClient) -> None:
    response = await client.get("/_test/errors/crash")
    assert response.status_code == 500
    assert response.json() == {
        "detail": "Internal server error",
        "code": "internal_error",
        "request_id": response.headers["X-Request-ID"],
    }
    assert INTERNAL_DETAIL not in response.text
    assert "RuntimeError" not in response.text


async def test_unhandled_error_has_cors_and_is_logged_once(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    # raise_app_exceptions=True: исключение, ушедшее к серверу, упало бы здесь
    transport = ASGITransport(app=app)
    with caplog.at_level(logging.INFO):
        async with AsyncClient(transport=transport, base_url="http://test") as raw_client:
            response = await raw_client.get("/_test/errors/crash", headers={"Origin": ORIGIN})
    assert response.status_code == 500
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
    assert response.json()["request_id"] == response.headers["X-Request-ID"]

    with_traceback = [record for record in caplog.records if _has_traceback(record)]
    assert len(with_traceback) == 1
    event = with_traceback[0].msg
    assert isinstance(event, dict)
    assert event["event"] == "unhandled_error"


async def test_error_after_response_started_is_reraised(app: FastAPI) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as raw_client:
        with pytest.raises(RuntimeError, match=INTERNAL_DETAIL):
            await raw_client.get("/_test/errors/crash-mid-stream")


def _has_traceback(record: logging.LogRecord) -> bool:
    # structlog передаёт в stdlib словарь события, exc_info остаётся внутри него
    if record.exc_info:
        return True
    return isinstance(record.msg, dict) and bool(record.msg.get("exc_info"))
