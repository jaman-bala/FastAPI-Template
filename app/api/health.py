import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(prefix="/health", tags=["health"])
logger = structlog.get_logger(__name__)

CHECK_TIMEOUT_SECONDS = 3
_pending: set[asyncio.Task[None]] = set()


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    engine: AsyncEngine = request.app.state.engine
    redis: Redis = request.app.state.redis

    async def check_postgres() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("select 1"))

    async def check_redis() -> None:
        await redis.ping()

    postgres_ok, redis_ok = await asyncio.gather(
        _run_check("postgres", check_postgres), _run_check("redis", check_redis)
    )
    checks = {"postgres": "ok" if postgres_ok else "fail", "redis": "ok" if redis_ok else "fail"}
    if postgres_ok and redis_ok:
        return JSONResponse({"status": "ok", "checks": checks})
    return JSONResponse({"status": "unavailable", "checks": checks}, status_code=503)


async def _run_check(name: str, check: Callable[[], Coroutine[Any, Any, None]]) -> bool:
    task = asyncio.create_task(check())
    # asyncio.timeout здесь не годится: он ждёт, пока отменённая задача закончит очистку,
    # а закрытие зависшего соединения тянется дольше таймаута (проверено: 5 с вместо 3)
    done, _ = await asyncio.wait({task}, timeout=CHECK_TIMEOUT_SECONDS)
    if not done:
        task.cancel()
        _pending.add(task)
        task.add_done_callback(_forget)
        logger.warning("readiness_check_failed", check=name, error="timeout")
        return False
    exc = task.exception()
    if exc is not None:
        # Причина только в лог: в ответе она раскрыла бы внутреннее устройство
        logger.warning("readiness_check_failed", check=name, error=repr(exc))
        return False
    return True


def _forget(task: asyncio.Task[None]) -> None:
    _pending.discard(task)
    if not task.cancelled():
        task.exception()  # забираем исключение, чтобы asyncio не ругался в лог
