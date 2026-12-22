"""Команды обслуживания: uv run python -m app.cli --help"""

import asyncio
from typing import Annotated, NoReturn

import typer
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import InterfaceError, OperationalError

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.domain.exceptions import AppError
from app.infrastructure.database import create_engine, create_session_factory
from app.infrastructure.password_hasher import Argon2PasswordHasher
from app.infrastructure.rate_limiter import RedisRateLimiter
from app.infrastructure.redis import create_redis
from app.infrastructure.session_store import RedisSessionStore
from app.repositories.user_repo import SqlUserRepository
from app.schemas.types import Login
from app.services.auth_service import LoginLimits
from app.services.user_service import UserService

# Локальные переменные в traceback содержали бы введённый пароль
cli = typer.Typer(pretty_exceptions_show_locals=False, add_completion=False, no_args_is_help=True)

# Нет соединения с PostgreSQL или Redis: asyncpg бросает встроенные OSError при подключении
UNAVAILABLE_ERRORS = (OSError, OperationalError, InterfaceError)

_LOGIN = TypeAdapter(Login)


@cli.callback()
def main() -> None:
    """Команды обслуживания приложения."""
    # Без callback typer с одной командой убрал бы её имя из командной строки


@cli.command("create-superuser")
def create_superuser(
    login: Annotated[
        str, typer.Option(prompt=True, help="Телефон в формате +<код><номер> или email")
    ],
) -> None:
    """Создаёт суперюзера. Пароль только скрытым вводом: аргумент остался бы в истории shell
    и в списке процессов."""
    try:
        normalized = _LOGIN.validate_python(login)
    except ValidationError as exc:
        _fail(exc.errors()[0]["msg"])
    password: str = typer.prompt("Password", hide_input=True, confirmation_prompt=True)

    settings = get_settings()
    configure_logging(settings.MODE)
    try:
        user_id = asyncio.run(_create_superuser(settings, normalized, password))
    except AppError as exc:
        _fail(exc.message)
    except UNAVAILABLE_ERRORS as exc:
        _fail(f"Database or Redis is unavailable: {type(exc).__name__}")
    typer.echo(f"Superuser created: {user_id}")


async def _create_superuser(settings: Settings, login: str, password: str) -> str:
    # Те же объекты, что собирает app/main.py
    engine = create_engine(settings)
    try:
        redis = create_redis(settings)
        try:
            async with create_session_factory(engine).begin() as session:
                service = UserService(
                    users=SqlUserRepository(session),
                    sessions=RedisSessionStore(
                        redis,
                        ttl_seconds=settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
                        max_sessions=settings.MAX_SESSIONS_PER_USER,
                    ),
                    passwords=Argon2PasswordHasher(),
                    limiter=RedisRateLimiter(redis),
                    limits=LoginLimits(
                        per_account=settings.LOGIN_MAX_ATTEMPTS_PER_ACCOUNT,
                        per_ip=settings.LOGIN_MAX_ATTEMPTS_PER_IP,
                        window_seconds=settings.LOGIN_WINDOW_SECONDS,
                    ),
                )
                user = await service.create_superuser(login, password)
                return str(user.id)
        finally:
            await redis.aclose()
    finally:
        await engine.dispose()


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(1)


if __name__ == "__main__":
    cli()
