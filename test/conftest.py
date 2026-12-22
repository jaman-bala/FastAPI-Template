import asyncio
import io
import os
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from alembic.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer
from testcontainers.core.container import DockerContainer
from types_aiobotocore_s3 import S3Client

from alembic import command
from app.core.config import Settings, get_settings
from app.domain.enums import UserRole
from app.domain.users import User
from app.infrastructure.password_hasher import Argon2PasswordHasher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REDIS_PASSWORD = "test-redis-password"
USER_PHONE = "+996700000001"
USER_EMAIL = "person@example.com"
USER_PASSWORD = "correct-horse-battery-staple"

# Значения для Settings без инфраструктуры; адреса Postgres и Redis подставляет фикстура
BASE_ENV: dict[str, str] = {
    "MODE": "test",
    "POSTGRES_HOST": "localhost",
    "POSTGRES_PORT": "5432",
    "POSTGRES_USER": "test",
    "POSTGRES_PASSWORD": "test-postgres-password",
    "POSTGRES_DB": "test",
    "REDIS_HOST": "localhost",
    "REDIS_PORT": "6379",
    "REDIS_PASSWORD": REDIS_PASSWORD,
    "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-characters",
    "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
    "REFRESH_TOKEN_EXPIRE_DAYS": "30",
}

# До импорта app.main (в фикстуре app и в тестовых модулях): модуль при импорте создаёт
# приложение и читает настройки
os.environ.update(BASE_ENV)
get_settings.cache_clear()


def make_settings(**overrides: Any) -> Settings:
    """Settings только из BASE_ENV и overrides: ни .env репозитория, ни окружение не влияют."""
    values: dict[str, Any] = {**BASE_ENV, **overrides}
    return Settings(_env_file=None, **values)


@pytest.fixture(scope="session")
def infrastructure() -> Iterator[dict[str, str]]:
    postgres = PostgresContainer(
        "postgres:18-alpine", username="test", password="test-postgres-password", dbname="test"
    )
    redis = RedisContainer("redis:8-alpine", password=REDIS_PASSWORD)
    with postgres, redis:
        env = {
            **BASE_ENV,
            "POSTGRES_HOST": postgres.get_container_host_ip(),
            "POSTGRES_PORT": str(postgres.get_exposed_port(5432)),
            "REDIS_HOST": redis.get_container_host_ip(),
            "REDIS_PORT": str(redis.get_exposed_port(6379)),
        }
        # Окружение главнее .env: alembic/env.py и get_settings() увидят контейнеры
        os.environ.update(env)
        get_settings.cache_clear()
        # Синхронная фикстура: env.py вызывает asyncio.run, внутри работающего цикла нельзя
        command.upgrade(Config(str(PROJECT_ROOT / "alembic.ini")), "head")
        yield env


@pytest.fixture(scope="session")
def settings(infrastructure: dict[str, str]) -> Settings:
    return make_settings(**infrastructure)


@pytest.fixture(scope="session")
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    # Импорт здесь: app.main при импорте создаёт приложение, окружение уже должно быть готово
    from app.main import create_app

    application = create_app(settings)
    # ASGITransport не запускает lifespan, входим в него сами
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
def session_factory(app: FastAPI) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = app.state.session_factory
    return factory


@pytest.fixture
async def clean_db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[None]:
    yield
    async with session_factory.begin() as session:
        await session.execute(text("TRUNCATE users CASCADE"))


@pytest.fixture
async def clean_redis(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.redis.flushdb()


@pytest.fixture
async def client(app: FastAPI, clean_db: None, clean_redis: None) -> AsyncIterator[AsyncClient]:
    # raise_app_exceptions=False: проверяем ответ 500, а не исключение в тесте
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture(scope="session")
async def password_hash() -> str:
    # Argon2 медленный намеренно: один хеш на все тесты
    return await Argon2PasswordHasher().hash(USER_PASSWORD)


async def create_user(
    factory: async_sessionmaker[AsyncSession],
    phone: str | None,
    hashed_password: str,
    role: UserRole = UserRole.USER,
    is_active: bool = True,
    email: str | None = None,
) -> User:
    async with factory.begin() as session:
        user = User(
            phone=phone,
            email=email,
            hashed_password=hashed_password,
            role=role,
            is_active=is_active,
        )
        session.add(user)
        await session.flush()
    return user


@pytest.fixture
async def user(
    session_factory: async_sessionmaker[AsyncSession], password_hash: str, clean_db: None
) -> User:
    return await create_user(session_factory, USER_PHONE, password_hash)


SEAWEEDFS_IMAGE = "chrislusf/seaweedfs:4.52"
SEAWEEDFS_KEY = "seaweedfs"
SEAWEEDFS_COMMAND = (
    "server -dir=/data -ip.bind=0.0.0.0 -volume.max=0 -master.volumeSizeLimitMB=64 "
    "-filer -s3 -s3.port=8333 -s3.iam=false -s3.config=/etc/seaweedfs/s3.json"
)


@asynccontextmanager
async def s3_client(settings: Settings) -> AsyncIterator[S3Client]:
    async with get_session().create_client(
        "s3",
        endpoint_url=settings.SEAWEEDFS_S3_ENDPOINT,
        region_name=settings.SEAWEEDFS_REGION,
        aws_access_key_id=SEAWEEDFS_KEY,
        aws_secret_access_key=SEAWEEDFS_KEY,
        config=AioConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
    ) as client:
        yield client


async def bucket_keys(settings: Settings) -> set[str]:
    async with s3_client(settings) as client:
        response = await client.list_objects_v2(Bucket=settings.SEAWEEDFS_BUCKET_NAME)
    return {item["Key"] for item in response.get("Contents", []) if "Key" in item}


async def clear_bucket(settings: Settings) -> None:
    keys = await bucket_keys(settings)
    async with s3_client(settings) as client:
        for key in keys:
            await client.delete_object(Bucket=settings.SEAWEEDFS_BUCKET_NAME, Key=key)


async def _create_bucket_when_ready(settings: Settings, timeout_seconds: float = 60) -> None:
    deadline = time.monotonic() + timeout_seconds
    bucket = settings.SEAWEEDFS_BUCKET_NAME
    while True:
        try:
            async with s3_client(settings) as client:
                with suppress(client.exceptions.BucketAlreadyOwnedByYou):
                    await client.create_bucket(Bucket=bucket)
                await client.put_object(Bucket=bucket, Key="probe", Body=b"probe")
                await client.delete_object(Bucket=bucket, Key="probe")
            return
        except BotoCoreError, ClientError:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.5)


@pytest.fixture(scope="session")
def seaweedfs() -> Iterator[dict[str, str]]:
    container = (
        DockerContainer(SEAWEEDFS_IMAGE)
        .with_command(SEAWEEDFS_COMMAND)
        .with_volume_mapping(
            str(PROJECT_ROOT / "docker" / "seaweedfs" / "s3.json"), "/etc/seaweedfs/s3.json"
        )
        .with_exposed_ports(8333)
    )
    with container:
        endpoint = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8333)}"
        env = {
            "FILE_STORAGE": "s3",
            "SEAWEEDFS_S3_ENDPOINT": endpoint,
            "SEAWEEDFS_PUBLIC_URL": endpoint,
            "SEAWEEDFS_ACCESS_KEY": SEAWEEDFS_KEY,
            "SEAWEEDFS_SECRET_KEY": SEAWEEDFS_KEY,
        }
        asyncio.run(_create_bucket_when_ready(make_settings(**env)))
        yield env


def image_bytes(
    format: str = "JPEG",
    size: tuple[int, int] = (64, 48),
    mode: str = "RGB",
    color: Any = (200, 30, 30),
    **save_options: Any,
) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, format=format, **save_options)
    return buffer.getvalue()
