import asyncio
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from conftest import bucket_keys, make_settings

from app.core.config import Settings
from app.domain.exceptions import StorageUnavailableError
from app.infrastructure.storage import S3FileStorage, create_file_storage

CONTENT = b"avatar-bytes"
CONTENT_TYPE = "image/webp"
UNREACHABLE = "http://127.0.0.1:9"


@pytest.fixture(scope="module")
def storage_settings(seaweedfs: dict[str, str]) -> Settings:
    return make_settings(**seaweedfs)


@pytest.fixture
async def storage(storage_settings: Settings) -> AsyncIterator[S3FileStorage]:
    async with create_file_storage(storage_settings) as file_storage:
        yield file_storage


def _key() -> str:
    return f"{uuid.uuid4().hex}.webp"


async def _get(url: str) -> httpx.Response:
    async with httpx.AsyncClient() as client:
        return await client.get(url)


async def test_put_and_signed_link_opens(
    storage: S3FileStorage, storage_settings: Settings
) -> None:
    key = _key()
    await storage.put(key, CONTENT, CONTENT_TYPE)

    response = await _get(await storage.url(key))

    assert response.status_code == 200
    assert response.content == CONTENT
    assert response.headers["content-type"] == CONTENT_TYPE
    assert key in await bucket_keys(storage_settings)


async def test_link_is_signed_for_public_url(seaweedfs: dict[str, str]) -> None:
    settings = make_settings(**{**seaweedfs, "SEAWEEDFS_PUBLIC_URL": "https://cdn.example.com"})
    async with create_file_storage(settings) as file_storage:
        url = await file_storage.url(_key())
    assert url.startswith("https://cdn.example.com/avatars/")
    assert "X-Amz-Signature=" in url


async def test_anonymous_access_denied(storage: S3FileStorage, storage_settings: Settings) -> None:
    key = _key()
    await storage.put(key, CONTENT, CONTENT_TYPE)
    bucket_url = (
        f"{storage_settings.SEAWEEDFS_S3_ENDPOINT}/{storage_settings.SEAWEEDFS_BUCKET_NAME}"
    )

    assert (await _get(f"{bucket_url}/{key}")).status_code == 403
    assert (await _get(bucket_url)).status_code == 403


async def test_tampered_link_denied(storage: S3FileStorage) -> None:
    key = _key()
    await storage.put(key, CONTENT, CONTENT_TYPE)
    url = await storage.url(key)
    assert (await _get(url.replace(key, _key()))).status_code == 403


async def test_expired_link_denied(seaweedfs: dict[str, str]) -> None:
    settings = make_settings(**seaweedfs, AVATAR_URL_TTL_SECONDS=1)
    async with create_file_storage(settings) as file_storage:
        key = _key()
        await file_storage.put(key, CONTENT, CONTENT_TYPE)
        url = await file_storage.url(key)
        await asyncio.sleep(2.5)
        assert (await _get(url)).status_code == 403


async def test_delete_is_idempotent(storage: S3FileStorage, storage_settings: Settings) -> None:
    key = _key()
    await storage.put(key, CONTENT, CONTENT_TYPE)

    await storage.delete(key)
    await storage.delete(key)

    assert key not in await bucket_keys(storage_settings)
    assert (await _get(await storage.url(key))).status_code == 404


async def test_unreachable_storage_raises_storage_unavailable(seaweedfs: dict[str, str]) -> None:
    settings = make_settings(**{**seaweedfs, "SEAWEEDFS_S3_ENDPOINT": UNREACHABLE})
    async with create_file_storage(settings) as file_storage:
        with pytest.raises(StorageUnavailableError):
            await file_storage.put(_key(), CONTENT, CONTENT_TYPE)
        with pytest.raises(StorageUnavailableError):
            await file_storage.delete(_key())
        assert (await file_storage.url(_key())).startswith(seaweedfs["SEAWEEDFS_PUBLIC_URL"])


async def test_wrong_credentials_raise_storage_unavailable(seaweedfs: dict[str, str]) -> None:
    settings = make_settings(**{**seaweedfs, "SEAWEEDFS_SECRET_KEY": "wrong-secret"})
    async with create_file_storage(settings) as file_storage:
        with pytest.raises(StorageUnavailableError):
            await file_storage.put(_key(), CONTENT, CONTENT_TYPE)
