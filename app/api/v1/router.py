from typing import Any

from fastapi import APIRouter

from app.api.v1 import auth, avatars, notes, password_reset, users
from app.schemas.errors import ErrorResponse, ValidationErrorResponse

COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    413: {
        "model": ErrorResponse,
        "description": "Тело запроса больше MAX_REQUEST_BODY_KB (`content_too_large`)",
    },
    422: {"model": ValidationErrorResponse, "description": "Ошибка валидации запроса"},
    500: {"model": ErrorResponse, "description": "Внутренняя ошибка сервера"},
    503: {"model": ErrorResponse, "description": "БД или Redis временно недоступны"},
}

router = APIRouter(prefix="/api/v1", responses=COMMON_RESPONSES)
router.include_router(auth.router)
router.include_router(users.router)
router.include_router(notes.router)

# Подключает create_app, только если OTP включён: иначе эндпоинтов нет и в документации
otp_router = APIRouter(prefix="/api/v1", responses=COMMON_RESPONSES)
otp_router.include_router(password_reset.router)

files_router = APIRouter(prefix="/api/v1", responses=COMMON_RESPONSES)
files_router.include_router(avatars.router)

# Эти эндпоинты сами читают тело со своим лимитом (MAX_FILE_SIZE_MB), общий лимит к ним не
# применяется. Новый эндпоинт загрузки добавьте сюда, иначе его ограничит MAX_REQUEST_BODY_KB
UPLOAD_PATHS: frozenset[str] = frozenset({files_router.prefix + avatars.router.prefix})
