import asyncio
import time

import pytest
from conftest import make_settings
from fastapi import APIRouter, FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies import SessionDep
from app.domain.exceptions import AlreadyExistsError
from app.domain.users import User
from app.infrastructure.database import create_engine
from app.repositories.user_repo import SqlUserRepository

PHONE = "+996700000001"

router = APIRouter(prefix="/_test/db")


@router.post("/commit")
async def create_and_commit(session: SessionDep) -> dict[str, str]:
    user = await SqlUserRepository(session).save(User(phone=PHONE, hashed_password="hash"))
    return {"id": str(user.id)}


@router.post("/rollback")
async def create_and_fail(session: SessionDep) -> None:
    await SqlUserRepository(session).save(User(phone=PHONE, hashed_password="hash"))
    raise RuntimeError("fail after insert")


@router.post("/failed-commit")
async def failing_commit(session: SessionDep) -> dict[str, str]:
    # Без flush: дубликат обнаружится только при commit, уже после выхода из эндпоинта
    session.add(User(phone=PHONE, hashed_password="hash"))
    return {"status": "ok"}


@pytest.fixture(scope="module", autouse=True)
def _routes(app: FastAPI) -> None:
    app.include_router(router)


async def _count_users(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        return await SqlUserRepository(session).count()


async def test_commit_persists(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    response = await client.post("/_test/db/commit")
    assert response.status_code == 200
    async with session_factory() as session:
        user = await SqlUserRepository(session).get_by_phone(PHONE)
    assert user is not None
    assert str(user.id) == response.json()["id"]
    assert user.role == "user"
    assert user.is_active is True


async def test_exception_rolls_back(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    response = await client.post("/_test/db/rollback")
    assert response.status_code == 500
    assert await _count_users(session_factory) == 0


async def test_failed_commit_returns_500(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    assert (await client.post("/_test/db/commit")).status_code == 200
    response = await client.post("/_test/db/failed-commit")
    assert response.status_code == 500
    assert await _count_users(session_factory) == 1


async def test_duplicate_phone_raises_already_exists(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    async with session_factory.begin() as session:
        await SqlUserRepository(session).save(User(phone=PHONE, hashed_password="hash"))
    with pytest.raises(AlreadyExistsError):
        async with session_factory.begin() as session:
            await SqlUserRepository(session).save(User(phone=PHONE, hashed_password="hash"))


async def test_updated_at_readable_after_update(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    async with session_factory.begin() as session:
        user = await SqlUserRepository(session).save(User(phone=PHONE, hashed_password="hash"))
        created = user.updated_at
    # now() — время начала транзакции; пауза, чтобы новая транзакция дала другое значение
    await asyncio.sleep(0.01)
    async with session_factory.begin() as session:
        fetched = await session.get(User, user.id)
        assert fetched is not None
        fetched.first_name = "Name"
        await session.flush()
        # Без eager_defaults здесь был бы MissingGreenlet
        assert fetched.updated_at > created


async def test_invalid_role_rejected_by_db(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    with pytest.raises(IntegrityError):
        async with session_factory.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO users (phone, hashed_password, role) "
                    "VALUES (:phone, 'hash', 'root')"
                ),
                {"phone": PHONE},
            )


async def test_user_without_phone_and_email_rejected_by_db(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    with pytest.raises(IntegrityError, match="ck_users_login_present"):
        async with session_factory.begin() as session:
            await SqlUserRepository(session).save(User(hashed_password="hash"))


async def test_get_by_login_picks_column(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    async with session_factory.begin() as session:
        repo = SqlUserRepository(session)
        by_phone = await repo.save(User(phone=PHONE, hashed_password="hash"))
        by_email = await repo.save(User(email="person@example.com", hashed_password="hash"))
    async with session_factory() as session:
        repo = SqlUserRepository(session)
        found_by_phone = await repo.get_by_login(PHONE)
        found_by_email = await repo.get_by_login("person@example.com")
        missing = await repo.get_by_login("+996700000999")
    assert found_by_phone is not None
    assert found_by_phone.id == by_phone.id
    assert found_by_email is not None
    assert found_by_email.id == by_email.id
    assert missing is None


async def test_list_is_ordered_and_paginated(
    session_factory: async_sessionmaker[AsyncSession], clean_db: None
) -> None:
    async with session_factory.begin() as session:
        repo = SqlUserRepository(session)
        for index in range(3):
            await repo.save(User(phone=f"+99670000001{index}", hashed_password="hash"))
    async with session_factory() as session:
        repo = SqlUserRepository(session)
        page = await repo.list(limit=2, offset=1)
        assert await repo.count() == 3
    assert len(page) == 2
    assert page[0].id < page[1].id


async def test_statement_timeout_cancels_long_query(infrastructure: dict[str, str]) -> None:
    engine = create_engine(make_settings(**infrastructure, DB_STATEMENT_TIMEOUT_SECONDS=1))
    try:
        started = time.monotonic()
        with pytest.raises(DBAPIError) as exc_info:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT pg_sleep(3)"))
        assert time.monotonic() - started < 2.5
        assert getattr(exc_info.value.orig, "sqlstate", None) == "57014"
    finally:
        await engine.dispose()
