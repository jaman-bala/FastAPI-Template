import re
import time
import uuid

import structlog
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response

REQUEST_ID_HEADER = "X-Request-ID"
# Чужой заголовок попадает в логи: принимаем только безопасный формат
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")

logger = structlog.get_logger("app.request")


class RequestContextMiddleware:
    """Request id в контексте логов и в ответе, одна строка лога на запрос."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = self._request_id(scope)
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        # Обработчики ошибок берут id из request.state, чтобы положить его в тело ответа
        scope.setdefault("state", {})["request_id"] = request_id

        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        path: str = scope["path"]
        log = not path.startswith("/health/")
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            # Сюда доходит только ошибка после начала ответа (остальные превращает в 500
            # UnhandledErrorMiddleware). Без traceback: его пишет uvicorn, с тем же request_id
            if log:
                logger.error(
                    "request_failed",
                    method=scope["method"],
                    path=path,
                    status=500,
                    duration_ms=self._elapsed_ms(started),
                )
            raise
        if log:
            logger.info(
                "request",
                method=scope["method"],
                path=path,
                status=status_code,
                duration_ms=self._elapsed_ms(started),
            )

    @staticmethod
    def _request_id(scope: Scope) -> str:
        for name, value in scope["headers"]:
            if name == b"x-request-id":
                candidate: str = value.decode("latin-1")
                if _REQUEST_ID_RE.fullmatch(candidate):
                    return candidate
                break
        return uuid.uuid4().hex

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 2)


class UnhandledErrorMiddleware:
    """Необработанное исключение -> 500 в нашем формате.

    Стоит внутри CORS: ответ 500 от встроенного ServerErrorMiddleware идёт мимо всех
    middleware, без CORS-заголовков (браузер прячет его от фронтенда) и без X-Request-ID,
    а исключение уходит в uvicorn, и тот закрывает соединение.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if response_started:
                # Заголовки уже ушли, 500 не отправить: пусть сервер оборвёт ответ
                raise
            # request_id в записи из contextvars; клиенту ничего о внутренностях
            logger.exception("unhandled_error")
            request_id: str | None = scope.get("state", {}).get("request_id")
            response = error_response(500, "Internal server error", "internal_error", request_id)
            await response(scope, receive, send)


class BodySizeLimitMiddleware:
    """Тело больше лимита -> 413 в нашем формате.

    FastAPI читает тело целиком до зависимостей, то есть до проверки токена и лимитов запросов:
    без ограничения клиент без токена может занять всю память. Встроенный max_body_size не
    подходит: при большом Content-Length он подменяет ответ обработчика своим 413 в text/plain,
    а не ErrorResponse. Поэтому исключение бросает receive, а ответ строит обработчик ошибок.
    """

    def __init__(
        self, app: ASGIApp, max_bytes: int, exempt_paths: frozenset[str] = frozenset()
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Точное сравнение: по префиксу лимит обошли бы и соседние пути (/avatar-something)
        if scope["type"] != "http" or scope["path"] in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        declared = self._declared_size(scope)
        received = 0

        async def receive_wrapper() -> Message:
            nonlocal received
            if declared is not None and declared > self.max_bytes:
                raise self._too_large()
            message = await receive()
            if message["type"] == "http.request":
                # Content-Length может отсутствовать (chunked) или врать
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise self._too_large()
            return message

        await self.app(scope, receive_wrapper, send)

    def _too_large(self) -> HTTPException:
        return HTTPException(
            status_code=413,
            detail=f"Request body is too large, maximum {self.max_bytes // 1024} KB",
        )

    @staticmethod
    def _declared_size(scope: Scope) -> int | None:
        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    return int(value)
                except ValueError:
                    return None
        return None
