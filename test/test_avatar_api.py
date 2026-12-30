import asyncio
import io
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from conftest import (
    USER_PASSWORD,
    USER_PHONE,
    bucket_keys,
    clear_bucket,
    create_user,
    image_bytes,
    make_settings,
)
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from PIL import Image
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import avatars
from app.core.config import Settings
from app.domain.enums import UserRole
from app.domain.users import User
from app.repositories.user_repo import SqlUserRepository
from app.services.avatar_service import UPLOADS_PER_HOUR

AVATAR_URL = "/api/v1/users/me/avatar"
ME_URL = "/api/v1/users/me"
USERS_URL = "/api/v1/users"
LOGIN_URL = "/api/v1/auth/login"
ADMIN_PHONE = "+996700000701"
KEY_RE = re.compile(r"^[0-9a-f]{32}\.webp$")
MAX_FILE_SIZE_MB = 1
MAX_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

Factory = async_sessionmaker[AsyncSession]


@asynccontextmanager
async def _started_app(settings: Settings) -> AsyncIterator[FastAPI]:
    from app.main import create_app

    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture(scope="module")
def avatar_settings(infrastructure: dict[str, str], seaweedfs: dict[str, str]) -> Settings:
    return make_settings(**{**infrastructure, **seaweedfs, "MAX_FILE_SIZE_MB": MAX_FILE_SIZE_MB})


@pytest.fixture(scope="module")
async def avatar_app(avatar_settings: Settings) -> AsyncIterator[FastAPI]:
    async with _started_app(avatar_settings) as application:
        yield application


@pytest.fixture
async def avatar_client(
    avatar_app: FastAPI, avatar_settings: Settings, clean_db: None, clean_redis: None
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=avatar_app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    await avatar_app.state.task_runner.wait(5)
    await clear_bucket(avatar_settings)


async def _headers(client: AsyncClient, phone: str = USER_PHONE) -> dict[str, str]:
    response = await client.post(LOGIN_URL, json={"login": phone, "password": USER_PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _upload(client: AsyncClient, headers: dict[str, str], data: bytes) -> Response:
    return await client.put(AVATAR_URL, content=data, headers=headers)


async def _download(url: str) -> Response:
    async with httpx.AsyncClient() as client:
        return await client.get(url)


async def _photo(factory: Factory, user_id: uuid.UUID) -> str | None:
    async with factory() as session:
        user = await session.get(User, user_id)
    assert user is not None
    return user.photo


async def test_full_flow(
    avatar_client: AsyncClient,
    avatar_settings: Settings,
    session_factory: Factory,
    password_hash: str,
    user: User,
) -> None:
    headers = await _headers(avatar_client)

    response = await _upload(avatar_client, headers, image_bytes("JPEG", size=(1200, 800)))

    assert response.status_code == 200, response.text
    body = response.json()
    assert "photo" not in body
    key = await _photo(session_factory, user.id)
    assert key is not None
    assert KEY_RE.fullmatch(key)
    assert str(user.id) not in key
    assert await bucket_keys(avatar_settings) == {key}

    downloaded = await _download(body["avatar_url"])
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "image/webp"
    image = Image.open(io.BytesIO(downloaded.content))
    assert (image.format, image.size) == ("WEBP", (512, 341))

    me = (await avatar_client.get(ME_URL, headers=headers)).json()
    assert me["avatar_url"]
    assert (await _download(me["avatar_url"])).status_code == 200

    await create_user(session_factory, ADMIN_PHONE, password_hash, role=UserRole.ADMIN)
    page = (
        await avatar_client.get(USERS_URL, headers=await _headers(avatar_client, ADMIN_PHONE))
    ).json()
    by_id = {item["id"]: item for item in page["items"]}
    assert by_id[str(user.id)]["avatar_url"]
    assert by_id[str(user.id)].keys() == body.keys()


async def test_user_without_avatar_has_null_url(avatar_client: AsyncClient, user: User) -> None:
    me = await avatar_client.get(ME_URL, headers=await _headers(avatar_client))
    assert me.json()["avatar_url"] is None


async def test_replacing_deletes_old_object(
    avatar_client: AsyncClient,
    avatar_app: FastAPI,
    avatar_settings: Settings,
    session_factory: Factory,
    user: User,
) -> None:
    headers = await _headers(avatar_client)
    first = await _upload(avatar_client, headers, image_bytes("PNG"))
    old_key = await _photo(session_factory, user.id)

    second = await _upload(avatar_client, headers, image_bytes("WEBP", color=(10, 200, 10)))
    await avatar_app.state.task_runner.wait(5)

    assert (first.status_code, second.status_code) == (200, 200)
    new_key = await _photo(session_factory, user.id)
    assert new_key != old_key
    assert await bucket_keys(avatar_settings) == {new_key}
    assert (await _download(first.json()["avatar_url"])).status_code == 404
    assert (await _download(second.json()["avatar_url"])).status_code == 200


async def test_failed_save_keeps_old_avatar_and_removes_new_object(
    avatar_client: AsyncClient,
    avatar_settings: Settings,
    session_factory: Factory,
    user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _headers(avatar_client)
    first = await _upload(avatar_client, headers, image_bytes("PNG"))
    old_key = await _photo(session_factory, user.id)

    async def failing_save(self: SqlUserRepository, entity: User) -> User:
        raise RuntimeError("save failed")

    monkeypatch.setattr(SqlUserRepository, "save", failing_save)
    response = await _upload(avatar_client, headers, image_bytes("JPEG"))

    assert response.status_code == 500
    assert await _photo(session_factory, user.id) == old_key
    assert await bucket_keys(avatar_settings) == {old_key}
    assert (await _download(first.json()["avatar_url"])).status_code == 200


async def test_too_large_by_content_length(avatar_client: AsyncClient, user: User) -> None:
    headers = {**await _headers(avatar_client), "Content-Length": str(MAX_BYTES + 1)}
    response = await _upload(avatar_client, headers, image_bytes("PNG"))
    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"


async def test_too_large_chunked_body_without_content_length(
    avatar_client: AsyncClient, avatar_settings: Settings, user: User
) -> None:
    sent = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal sent
        for _ in range(64):
            sent += 64 * 1024
            yield b"\x00" * 64 * 1024

    response = await avatar_client.put(
        AVATAR_URL, content=body(), headers=await _headers(avatar_client)
    )

    assert response.request.headers.get("Transfer-Encoding") == "chunked"
    assert "Content-Length" not in response.request.headers
    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    assert sent < 64 * 64 * 1024
    assert await bucket_keys(avatar_settings) == set()


async def test_avatar_upload_is_not_limited_by_body_limit(
    avatar_settings: Settings, user: User, clean_redis: None
) -> None:
    # Здесь MAX_FILE_SIZE_MB равен общему лимиту по умолчанию, поэтому общий уменьшаем
    small_limit = avatar_settings.model_copy(update={"MAX_REQUEST_BODY_KB": 1})
    async with _started_app(small_limit) as application:
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await _upload(client, await _headers(client), b"\x00" * 2048)

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_image"


async def test_slow_upload_times_out(
    avatar_client: AsyncClient, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(avatars, "UPLOAD_TIMEOUT_SECONDS", 0.2)

    async def body() -> AsyncIterator[bytes]:
        yield b"\x89PNG"
        await asyncio.sleep(1)
        yield b"\x00"

    response = await avatar_client.put(
        AVATAR_URL, content=body(), headers=await _headers(avatar_client)
    )
    assert response.status_code == 408
    assert response.json()["code"] == "upload_timeout"


@pytest.mark.parametrize(
    "data",
    [b"", b"not an image", image_bytes("GIF")],
    ids=["empty", "text", "gif"],
)
async def test_invalid_image_rejected(
    avatar_client: AsyncClient, avatar_settings: Settings, user: User, data: bytes
) -> None:
    response = await _upload(avatar_client, await _headers(avatar_client), data)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_image"
    assert await bucket_keys(avatar_settings) == set()


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_requires_token(avatar_client: AsyncClient, method: str) -> None:
    response = await avatar_client.request(method, AVATAR_URL, content=image_bytes("PNG"))
    assert response.status_code == 401
    assert response.json()["code"] == "authentication_failed"


async def test_upload_limit(avatar_client: AsyncClient, user: User) -> None:
    headers = await _headers(avatar_client)
    for _ in range(UPLOADS_PER_HOUR):
        assert (await _upload(avatar_client, headers, b"")).status_code == 422

    response = await _upload(avatar_client, headers, image_bytes("PNG"))

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0


async def test_delete_is_idempotent(
    avatar_client: AsyncClient,
    avatar_app: FastAPI,
    avatar_settings: Settings,
    session_factory: Factory,
    user: User,
) -> None:
    headers = await _headers(avatar_client)
    uploaded = await _upload(avatar_client, headers, image_bytes("PNG"))

    first = await avatar_client.delete(AVATAR_URL, headers=headers)
    await avatar_app.state.task_runner.wait(5)
    second = await avatar_client.delete(AVATAR_URL, headers=headers)

    assert (first.status_code, second.status_code) == (204, 204)
    assert await _photo(session_factory, user.id) is None
    assert await bucket_keys(avatar_settings) == set()
    assert (await _download(uploaded.json()["avatar_url"])).status_code == 404
    me = await avatar_client.get(ME_URL, headers=headers)
    assert me.json()["avatar_url"] is None


async def test_user_blocked_during_upload(
    avatar_client: AsyncClient,
    avatar_settings: Settings,
    session_factory: Factory,
    user: User,
) -> None:
    headers = await _headers(avatar_client)
    data = image_bytes("PNG")

    async def body() -> AsyncIterator[bytes]:
        async with session_factory.begin() as session:
            await session.execute(update(User).where(User.id == user.id).values(is_active=False))
        yield data

    response = await avatar_client.put(AVATAR_URL, content=body(), headers=headers)

    assert response.status_code == 401
    assert await _photo(session_factory, user.id) is None
    assert await bucket_keys(avatar_settings) == set()


async def test_storage_down(
    avatar_settings: Settings,
    session_factory: Factory,
    password_hash: str,
    clean_db: None,
    clean_redis: None,
) -> None:
    down = avatar_settings.model_copy(update={"SEAWEEDFS_S3_ENDPOINT": "http://127.0.0.1:9"})
    async with _started_app(down) as application:
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            user = await create_user(session_factory, USER_PHONE, password_hash)
            async with session_factory.begin() as session:
                await session.execute(
                    update(User).where(User.id == user.id).values(photo=f"{uuid.uuid4().hex}.webp")
                )
            headers = await _headers(client)

            upload = await _upload(client, headers, image_bytes("PNG"))
            me = await client.get(ME_URL, headers=headers)

        assert upload.status_code == 503
        assert upload.json()["code"] == "storage_unavailable"
        assert me.status_code == 200
        assert me.json()["avatar_url"].startswith(avatar_settings.SEAWEEDFS_PUBLIC_URL)


async def test_without_file_storage_avatar_is_absent(
    client: AsyncClient, app: FastAPI, session_factory: Factory, user: User
) -> None:
    assert app.state.settings.FILE_STORAGE == "none"
    assert app.state.settings.SEAWEEDFS_ACCESS_KEY is None
    assert app.state.file_storage is None
    headers = await _headers(client)
    async with session_factory.begin() as session:
        await session.execute(update(User).where(User.id == user.id).values(photo="old.webp"))

    assert (await _upload(client, headers, image_bytes())).status_code == 404
    assert (await client.delete(AVATAR_URL, headers=headers)).status_code == 404
    assert (await client.get(ME_URL, headers=headers)).json()["avatar_url"] is None
    assert AVATAR_URL not in (await client.get("/openapi.json")).json()["paths"]
