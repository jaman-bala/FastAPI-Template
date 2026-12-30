from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app.api import docs, health
from app.api.errors import register_exception_handlers
from app.api.middleware import (
    REQUEST_ID_HEADER,
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    UnhandledErrorMiddleware,
)
from app.api.v1.router import UPLOAD_PATHS, files_router, otp_router
from app.api.v1.router import router as v1_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.infrastructure.database import create_engine, create_session_factory
from app.infrastructure.image_processor import PillowImageProcessor
from app.infrastructure.jwt_codec import JwtTokenCodec
from app.infrastructure.otp_console import ConsoleOtpProvider
from app.infrastructure.otp_nikita import NikitaOtpProvider, create_nikita_client
from app.infrastructure.otp_store import RedisOtpStore
from app.infrastructure.password_hasher import Argon2PasswordHasher
from app.infrastructure.rate_limiter import RedisRateLimiter
from app.infrastructure.redis import create_redis
from app.infrastructure.session_store import RedisSessionStore
from app.infrastructure.storage import create_file_storage
from app.infrastructure.task_runner import TaskRunner
from app.services.otp_service import OtpService
from app.services.ports import OtpProvider

# Сколько при остановке ждать фоновые задачи, которые ещё выполняются
BACKGROUND_SHUTDOWN_TIMEOUT_SECONDS = 10


@asynccontextmanager
async def otp_lifespan(app: FastAPI, settings: Settings, redis: Redis) -> AsyncIterator[None]:
    """OTP_PROVIDER=none: ничего не создаётся."""
    if settings.OTP_PROVIDER == "none":
        yield
        return
    ttl_seconds = settings.OTP_TTL_MINUTES * 60
    client = create_nikita_client(settings) if settings.OTP_PROVIDER == "nikita" else None
    provider: OtpProvider = (
        NikitaOtpProvider(client) if client else ConsoleOtpProvider(redis, ttl_seconds)
    )
    app.state.otp_service = OtpService(
        provider, RedisOtpStore(redis, ttl_seconds), app.state.rate_limiter
    )
    try:
        yield
    finally:
        if client:
            await client.aclose()


@asynccontextmanager
async def file_storage_lifespan(app: FastAPI, settings: Settings) -> AsyncIterator[None]:
    if settings.FILE_STORAGE == "none":
        app.state.file_storage = None
        yield
        return
    async with create_file_storage(settings) as storage:
        app.state.file_storage = storage
        app.state.image_processor = PillowImageProcessor()
        yield


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.MODE)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            engine = create_engine(settings)
            stack.push_async_callback(engine.dispose)
            redis = create_redis(settings)
            stack.push_async_callback(redis.aclose)
            app.state.engine = engine
            app.state.session_factory = create_session_factory(engine)
            app.state.redis = redis
            # Долгоживущие объекты создаются один раз; сервис собирается на запрос
            # в app/api/dependencies.py
            app.state.session_store = RedisSessionStore(
                redis,
                ttl_seconds=settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
                max_sessions=settings.MAX_SESSIONS_PER_USER,
            )
            app.state.token_codec = JwtTokenCodec(settings)
            app.state.password_hasher = Argon2PasswordHasher()
            app.state.rate_limiter = RedisRateLimiter(redis)
            await stack.enter_async_context(file_storage_lifespan(app, settings))
            await stack.enter_async_context(otp_lifespan(app, settings, redis))
            runner = TaskRunner()
            app.state.task_runner = runner
            try:
                yield
            finally:
                await runner.wait(BACKGROUND_SHUTDOWN_TIMEOUT_SECONDS)

    is_prod = settings.MODE == "PROD"
    app = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.PROJECT_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None if is_prod else "/openapi.json",
    )

    app.state.settings = settings
    register_exception_handlers(app)

    # Порядок снаружи внутрь: RequestContext -> CORS -> UnhandledError -> BodySizeLimit
    # (add_middleware кладёт новый слой снаружи). RequestContext видит все запросы, включая
    # отклонённые CORS; UnhandledError внутри CORS, чтобы ответ 500 получил CORS-заголовки;
    # BodySizeLimit только бросает исключение, ответ 413 строит обработчик ошибок внутри него
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=settings.MAX_REQUEST_BODY_KB * 1024,
        exempt_paths=UPLOAD_PATHS if settings.FILE_STORAGE != "none" else frozenset(),
    )
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        # Токены передаются в теле и в Authorization, cookie не нужны
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        # Без expose фронтенд не прочитает эти заголовки из JS
        expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
    )
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router)
    app.include_router(v1_router)
    if settings.OTP_PROVIDER != "none":
        app.include_router(otp_router)
    if settings.FILE_STORAGE != "none":
        app.include_router(files_router)
    if not is_prod:
        app.include_router(docs.router)
    return app


app = create_app()
