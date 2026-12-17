import asyncio
from collections.abc import AsyncIterator, Awaitable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import TYPE_CHECKING

import aiohttp
import structlog
from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings
from app.domain.exceptions import StorageUnavailableError

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

logger = structlog.get_logger(__name__)

OPERATION_TIMEOUT_SECONDS = 15
STORAGE_UNAVAILABLE_MESSAGE = "File storage is temporarily unavailable"
_CLIENT_CONFIG = AioConfig(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    connect_timeout=3,
    read_timeout=10,
    retries={"max_attempts": 2},
)
_STORAGE_ERRORS = (BotoCoreError, ClientError, aiohttp.ClientError, TimeoutError)


class S3FileStorage:
    def __init__(
        self, client: S3Client, signer: S3Client, bucket: str, url_ttl_seconds: int
    ) -> None:
        self._client = client
        self._signer = signer
        self._bucket = bucket
        self._url_ttl = url_ttl_seconds

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self._call(
            "put",
            self._client.put_object(
                Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
            ),
        )

    async def delete(self, key: str) -> None:
        await self._call("delete", self._client.delete_object(Bucket=self._bucket, Key=key))

    async def url(self, key: str) -> str:
        return await self._signer.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=self._url_ttl,
        )

    @staticmethod
    async def _call(operation: str, request: Awaitable[object]) -> None:
        try:
            async with asyncio.timeout(OPERATION_TIMEOUT_SECONDS):
                await request
        except _STORAGE_ERRORS as exc:
            details: dict[str, str] = {"error": type(exc).__name__}
            if isinstance(exc, ClientError):
                details["s3_code"] = str(exc.response.get("Error", {}).get("Code"))
            logger.error("storage_failed", operation=operation, **details)
            raise StorageUnavailableError(STORAGE_UNAVAILABLE_MESSAGE) from None


@asynccontextmanager
async def create_file_storage(settings: Settings) -> AsyncIterator[S3FileStorage]:
    access_key, secret_key = settings.SEAWEEDFS_ACCESS_KEY, settings.SEAWEEDFS_SECRET_KEY
    if access_key is None or secret_key is None:
        raise ValueError("SEAWEEDFS_ACCESS_KEY and SEAWEEDFS_SECRET_KEY are required")
    session = get_session()
    async with AsyncExitStack() as stack:
        client, signer = [
            await stack.enter_async_context(
                session.create_client(
                    "s3",
                    endpoint_url=endpoint,
                    region_name=settings.SEAWEEDFS_REGION,
                    aws_access_key_id=access_key,
                    aws_secret_access_key=secret_key.get_secret_value(),
                    config=_CLIENT_CONFIG,
                )
            )
            for endpoint in (settings.SEAWEEDFS_S3_ENDPOINT, settings.SEAWEEDFS_PUBLIC_URL)
        ]
        yield S3FileStorage(
            client, signer, settings.SEAWEEDFS_BUCKET_NAME, settings.AVATAR_URL_TTL_SECONDS
        )
