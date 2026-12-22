from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.DB_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_pre_ping=True,
        # Postgres сам отменяет запрос или ожидание блокировки дольше предела: иначе зависший
        # запрос навсегда занял бы соединение пула
        connect_args={
            "timeout": 5,
            "server_settings": {
                "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_SECONDS * 1000)
            },
        },
        # Вне DEV параметры запросов (телефоны, хеши) не попадают в логи и тексты ошибок
        hide_parameters=settings.MODE != "DEV",
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
