from collections.abc import AsyncIterator

from httpx import AsyncClient, Response

from app.core.config import Settings

LOGIN_URL = "/api/v1/auth/login"
JSON_HEADERS = {"Content-Type": "application/json"}


def _payload(size: int) -> bytes:
    start, end = b'{"login": "', b'"}'
    return start + b"a" * (size - len(start) - len(end)) + end


def _limit(settings: Settings) -> int:
    return settings.MAX_REQUEST_BODY_KB * 1024


def _assert_too_large(response: Response, settings: Settings) -> None:
    assert response.status_code == 413
    assert response.json() == {
        "detail": f"Request body is too large, maximum {settings.MAX_REQUEST_BODY_KB} KB",
        "code": "content_too_large",
        "request_id": response.headers["X-Request-ID"],
    }


async def test_body_over_limit_is_413(client: AsyncClient, settings: Settings) -> None:
    response = await client.post(
        LOGIN_URL, content=_payload(_limit(settings) + 1), headers=JSON_HEADERS
    )
    _assert_too_large(response, settings)


async def test_chunked_body_over_limit_is_413(client: AsyncClient, settings: Settings) -> None:
    payload = _payload(_limit(settings) + 1)

    async def body() -> AsyncIterator[bytes]:
        step = 64 * 1024
        for start in range(0, len(payload), step):
            yield payload[start : start + step]

    response = await client.post(LOGIN_URL, content=body(), headers=JSON_HEADERS)

    assert "Content-Length" not in response.request.headers
    _assert_too_large(response, settings)


async def test_body_at_limit_is_not_413(client: AsyncClient, settings: Settings) -> None:
    response = await client.post(
        LOGIN_URL, content=_payload(_limit(settings)), headers=JSON_HEADERS
    )
    assert response.status_code != 413
