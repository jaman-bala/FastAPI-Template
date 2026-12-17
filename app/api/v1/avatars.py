import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from starlette.requests import ClientDisconnect

from app.api.dependencies import (
    AvatarServiceDep,
    FileStorageDep,
    PrincipalDep,
    SessionDep,
    SettingsDep,
    TaskRunnerDep,
)
from app.api.v1.users import user_response
from app.domain.exceptions import FileTooLargeError, InvalidImageError, UploadTimeoutError
from app.schemas.errors import ErrorResponse
from app.schemas.users import UserResponse

router = APIRouter(prefix="/users/me/avatar", tags=["users"])

UPLOAD_TIMEOUT_SECONDS = 60
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")

_UNAUTHORIZED: dict[str, Any] = {
    "model": ErrorResponse,
    "description": "Нет токена, он истёк или отозван, пользователь заблокирован",
}
_UPLOAD_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Клиент оборвал загрузку"},
    401: _UNAUTHORIZED,
    408: {
        "model": ErrorResponse,
        "description": f"Файл не загружен за {UPLOAD_TIMEOUT_SECONDS} с (`upload_timeout`)",
    },
    413: {"model": ErrorResponse, "description": "Файл больше MAX_FILE_SIZE_MB (`file_too_large`)"},
    422: {
        "model": ErrorResponse,
        "description": "Пустое тело, не JPEG/PNG/WebP, файл повреждён или больше 25 мегапикселей "
        "(`invalid_image`)",
    },
    429: {
        "model": ErrorResponse,
        "description": "Больше 20 загрузок в час",
        "headers": {
            "Retry-After": {
                "description": "Через сколько секунд можно повторить",
                "schema": {"type": "integer"},
            }
        },
    },
    503: {
        "model": ErrorResponse,
        "description": "БД или Redis недоступны (`service_unavailable`) "
        "или хранилище файлов недоступно (`storage_unavailable`)",
    },
}
_UPLOAD_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "description": "Файл картинки как есть, без multipart. Тип определяется по содержимому, "
        "Content-Type не проверяется",
        "content": {
            media_type: {"schema": {"type": "string", "format": "binary"}}
            for media_type in IMAGE_TYPES
        },
    }
}


@router.put(
    "",
    responses=_UPLOAD_RESPONSES,
    openapi_extra=_UPLOAD_BODY,
    description="Загружает аватар: JPEG, PNG или WebP до MAX_FILE_SIZE_MB. Хранится WebP "
    "до 512x512 без метаданных, старый файл удаляется.",
)
async def upload_avatar(
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
    service: AvatarServiceDep,
    storage: FileStorageDep,
    runner: TaskRunnerDep,
    settings: SettingsDep,
) -> UserResponse:
    user_id = principal.user.id
    await service.check_limit(user_id)
    max_mb = settings.MAX_FILE_SIZE_MB
    if _declared_size(request) > max_mb * 1024 * 1024:
        raise _too_large(max_mb)
    await session.commit()
    data = await _read_body(request, max_mb)
    user, old_key = await service.set(user_id, data)
    await session.commit()
    if old_key is not None:
        runner.start("avatar_delete", service.delete_file(old_key))
    return await user_response(user, storage)


@router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: _UNAUTHORIZED},
    description="Удаляет аватар. Повторный вызов тоже отвечает 204.",
)
async def delete_avatar(
    principal: PrincipalDep,
    session: SessionDep,
    service: AvatarServiceDep,
    runner: TaskRunnerDep,
) -> None:
    _, old_key = await service.remove(principal.user.id)
    await session.commit()
    if old_key is not None:
        runner.start("avatar_delete", service.delete_file(old_key))


def _declared_size(request: Request) -> int:
    try:
        return int(request.headers.get("content-length", "0"))
    except ValueError:
        return 0


def _too_large(max_mb: int) -> FileTooLargeError:
    return FileTooLargeError(f"File is too large, maximum {max_mb} MB")


async def _read_body(request: Request, max_mb: int) -> bytes:
    max_bytes = max_mb * 1024 * 1024
    chunks: list[bytes] = []
    size = 0
    try:
        async with asyncio.timeout(UPLOAD_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_bytes:
                    raise _too_large(max_mb)
                chunks.append(chunk)
    except TimeoutError:
        raise UploadTimeoutError(
            f"Upload took longer than {UPLOAD_TIMEOUT_SECONDS} seconds"
        ) from None
    except ClientDisconnect:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Client disconnected") from None
    if size == 0:
        raise InvalidImageError("Request body is empty, send the image file as the body")
    return b"".join(chunks)
