"""Тесты синхронные: команда сама вызывает asyncio.run, внутри работающего цикла так нельзя."""

import asyncio
from collections.abc import Iterator

import pytest
from conftest import make_settings
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from typer.testing import CliRunner

from app import cli as cli_module
from app.cli import cli
from app.core.config import get_settings
from app.domain.enums import UserRole
from app.domain.users import User
from app.infrastructure.password_hasher import Argon2PasswordHasher

PHONE = "+996700000401"
EMAIL = "admin@example.com"
PASSWORD = "correct-horse-battery-staple"

runner = CliRunner()


@pytest.fixture(autouse=True)
def _keep_test_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    # Команда настраивает логирование на sys.stderr, который CliRunner подменяет на время
    # вызова: после него обработчик писал бы в закрытый поток
    monkeypatch.setattr(cli_module, "configure_logging", lambda mode: None)


@pytest.fixture
def database(infrastructure: dict[str, str]) -> Iterator[None]:
    yield
    asyncio.run(_execute("TRUNCATE users CASCADE"))


async def _execute(statement: str) -> None:
    engine = create_async_engine(get_settings().DB_URL)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


async def _find(phone: str | None = PHONE, email: str | None = None) -> User | None:
    engine = create_async_engine(get_settings().DB_URL)
    try:
        async with async_sessionmaker(engine)() as session:
            query = select(User).where(User.phone == phone if phone else User.email == email)
            return await session.scalar(query)
    finally:
        await engine.dispose()


def _run(args: list[str], input: str) -> tuple[int, str, str]:
    result = runner.invoke(cli, args, input=input)
    return result.exit_code, result.stdout, result.stderr


def _password_input(password: str = PASSWORD, confirmation: str | None = None) -> str:
    return f"{password}\n{confirmation or password}\n"


def test_creates_superuser(database: None) -> None:
    code, stdout, stderr = _run(["create-superuser", "--login", PHONE], _password_input())
    assert code == 0, stderr
    assert "Superuser created" in stdout
    assert PASSWORD not in stdout + stderr

    user = asyncio.run(_find(PHONE))
    assert user is not None
    assert user.role == UserRole.SUPERUSER
    assert asyncio.run(Argon2PasswordHasher().verify(PASSWORD, user.hashed_password))


def test_phone_prompt_and_normalization(database: None) -> None:
    code, _, stderr = _run(["create-superuser"], f"+996 700 000 401\n{_password_input()}")
    assert code == 0, stderr
    assert asyncio.run(_find(PHONE)) is not None


@pytest.mark.parametrize("args", [["--login", "Admin@Example.COM"], []])
def test_creates_superuser_by_email(database: None, args: list[str]) -> None:
    prompt = "" if args else "Admin@Example.COM\n"
    code, _, stderr = _run(["create-superuser", *args], prompt + _password_input())
    assert code == 0, stderr
    user = asyncio.run(_find(None, EMAIL))
    assert user is not None
    assert (user.phone, user.role) == (None, UserRole.SUPERUSER)


def test_password_equal_to_email_is_rejected(database: None) -> None:
    email = "admin.person.name@example.com"
    code, stdout, stderr = _run(["create-superuser", "--login", email], _password_input(email))
    assert code == 1
    assert "email" in stderr
    assert email not in stdout + stderr
    assert asyncio.run(_find(None, email)) is None


def test_taken_phone(database: None) -> None:
    assert _run(["create-superuser", "--login", PHONE], _password_input())[0] == 0
    code, stdout, stderr = _run(["create-superuser", "--login", PHONE], _password_input())
    assert code == 1
    assert "already exists" in stderr
    assert "Traceback" not in stdout + stderr


def test_weak_password(database: None) -> None:
    weak = "abababababab"
    code, stdout, stderr = _run(["create-superuser", "--login", PHONE], _password_input(weak))
    assert code == 1
    assert "different characters" in stderr
    assert weak not in stdout + stderr
    assert asyncio.run(_find(PHONE)) is None


def test_mismatched_confirmation(database: None) -> None:
    # click переспрашивает; ввод кончился — команда прерывается, пользователь не создан
    code, stdout, stderr = _run(
        ["create-superuser", "--login", PHONE], _password_input(PASSWORD, "different-password-1")
    )
    assert code != 0
    assert "do not match" in stdout + stderr
    assert PASSWORD not in stdout + stderr
    assert asyncio.run(_find(PHONE)) is None


@pytest.mark.parametrize("login", ["garbage", "not-an@email"])
def test_invalid_login_fails_before_password_prompt(login: str) -> None:
    code, stdout, stderr = _run(["create-superuser", "--login", login], "")
    assert code == 1
    assert "Invalid login" in stderr
    assert login not in stderr
    assert "Password" not in stdout


def test_password_is_not_an_option() -> None:
    code, _, stderr = _run(["create-superuser", "--login", PHONE, "--password", PASSWORD], "")
    assert code == 2
    assert "No such option" in stderr


def test_database_unavailable(
    infrastructure: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Порт 1 закрыт: подключение отклоняется сразу
    settings = make_settings(**{**infrastructure, "POSTGRES_PORT": "1"})
    monkeypatch.setattr(cli_module, "get_settings", lambda: settings)
    code, stdout, stderr = _run(["create-superuser", "--login", PHONE], _password_input())
    assert code == 1
    assert "unavailable" in stderr
    assert "Traceback" not in stdout + stderr
    assert PASSWORD not in stdout + stderr
