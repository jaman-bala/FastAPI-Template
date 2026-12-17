import socket

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


async def test_live(client: AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready(client: AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


async def test_ready_503_when_redis_unreachable(settings: Settings) -> None:
    broken = settings.model_copy(update={"REDIS_HOST": "127.0.0.1", "REDIS_PORT": _closed_port()})
    app = create_app(broken)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"postgres": "ok", "redis": "fail"},
    }


async def test_login_503_when_redis_unreachable(settings: Settings) -> None:
    broken = settings.model_copy(update={"REDIS_HOST": "127.0.0.1", "REDIS_PORT": _closed_port()})
    await _assert_login_unavailable(create_app(broken))


async def test_login_503_when_postgres_unreachable(settings: Settings) -> None:
    broken = settings.model_copy(
        update={"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": _closed_port()}
    )
    await _assert_login_unavailable(create_app(broken))


async def _assert_login_unavailable(app: FastAPI) -> None:
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/auth/login", json={"login": "+996700000001", "password": "x"}
            )
    assert response.status_code == 503
    assert response.json()["code"] == "service_unavailable"
