import asyncio
from collections.abc import Coroutine
from typing import Any

import structlog
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.domain.exceptions import AppError

logger = structlog.get_logger(__name__)


class TaskRunner:
    """Задачи вне запроса. BackgroundTasks не подходят: Starlette выполняет их внутри цикла
    запроса, и следующий запрос по тому же keep-alive соединению ждал бы их окончания."""

    def __init__(self) -> None:
        # Ссылки на задачи: иначе незавершённую задачу может собрать GC
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, name: str, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(self._run(name, coro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait(self, max_seconds: float) -> None:
        """Ждёт текущие задачи не дольше max_seconds, оставшиеся отменяет. Вызывается при
        остановке до закрытия Redis и HTTP-клиентов, которыми задачи пользуются."""
        if not self._tasks:
            return
        _, pending = await asyncio.wait(set(self._tasks), timeout=max_seconds)
        for task in pending:
            task.cancel()
        if pending:
            logger.warning("background_tasks_cancelled", count=len(pending))
            await asyncio.wait(pending)

    @staticmethod
    async def _run(name: str, coro: Coroutine[Any, Any, None]) -> None:
        try:
            await coro
        except AppError as exc:
            logger.error("background_task_failed", task=name, error=exc.code)
        except (RedisConnectionError, RedisTimeoutError) as exc:
            logger.error("background_task_failed", task=name, error=type(exc).__name__)
        except Exception:
            # Ошибку задачи без обработчика asyncio напечатал бы мимо наших логов
            logger.exception("background_task_failed", task=name)
