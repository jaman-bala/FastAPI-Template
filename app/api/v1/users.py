import uuid
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies import CurrentUser, FileStorageDep, UserServiceDep, require
from app.domain.enums import Permission
from app.domain.users import User
from app.schemas.common import Page, PageParams
from app.schemas.errors import ErrorResponse
from app.schemas.users import (
    PasswordChange,
    PasswordSet,
    ProfileUpdate,
    RoleUpdate,
    StatusUpdate,
    UserCreate,
    UserResponse,
    UserUpdate,
)
from app.services.ports import FileStorage
from app.services.user_service import NewUser, ProfileChanges, UserChanges

router = APIRouter(prefix="/users", tags=["users"])

Viewer = Annotated[User, Depends(require(Permission.USERS_VIEW))]
Creator = Annotated[User, Depends(require(Permission.USERS_CREATE))]
Editor = Annotated[User, Depends(require(Permission.USERS_EDIT))]
RoleManager = Annotated[User, Depends(require(Permission.USERS_MANAGE_ROLES))]

_ERRORS: dict[int, dict[str, Any]] = {
    400: {"description": "Неверный текущий пароль (`wrong_current_password`)"},
    401: {"description": "Нет токена, он истёк или отозван"},
    403: {"description": "Не хватает прав на это действие или на этого пользователя"},
    404: {"description": "Пользователь не найден (`user_not_found`)"},
    409: {
        "description": "Телефон или email заняты (`phone_already_exists`, `email_already_exists`)"
    },
    429: {
        "description": "Слишком много попыток",
        "headers": {
            "Retry-After": {
                "description": "Через сколько секунд можно повторить",
                "schema": {"type": "integer"},
            }
        },
    },
}

_VALIDATION_OR_ERROR: dict[str, Any] = {
    "application/json": {
        "schema": {
            "anyOf": [
                {"$ref": "#/components/schemas/ValidationErrorResponse"},
                {"$ref": "#/components/schemas/ErrorResponse"},
            ]
        }
    }
}
_WEAK_PASSWORD_422: dict[str, Any] = {
    "description": "Ошибка валидации запроса (`validation_error`) или слабый пароль "
    "(`weak_password`, без `errors`)",
    "content": _VALIDATION_OR_ERROR,
}
_LOGIN_REQUIRED_422: dict[str, Any] = {
    "description": "Ошибка валидации запроса (`validation_error`) или у пользователя не осталось "
    "ни телефона, ни email (`login_required`, без `errors`)",
    "content": _VALIDATION_OR_ERROR,
}


def _responses(*statuses: int, weak_password: bool = False) -> dict[int | str, dict[str, Any]]:
    result: dict[int | str, dict[str, Any]] = {
        code: {"model": ErrorResponse, **_ERRORS[code]} for code in statuses
    }
    if weak_password:
        result[422] = _WEAK_PASSWORD_422
    return result


async def user_response(user: User, storage: FileStorage | None) -> UserResponse:
    response = UserResponse.model_validate(user)
    if user.photo is not None and storage is not None:
        response.avatar_url = await storage.url(user.photo)
    return response


@router.get("/me", responses=_responses(401))
async def read_me(user: CurrentUser, storage: FileStorageDep) -> UserResponse:
    return await user_response(user, storage)


@router.patch("/me", responses=_responses(401, 409))
async def update_me(
    body: ProfileUpdate, user: CurrentUser, service: UserServiceDep, storage: FileStorageDep
) -> UserResponse:
    changes = cast(ProfileChanges, body.model_dump(exclude_unset=True))
    return await user_response(await service.update_profile(user, changes), storage)


@router.post(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_responses(400, 401, 429, weak_password=True),
)
async def change_my_password(
    body: PasswordChange, user: CurrentUser, service: UserServiceDep
) -> None:
    await service.change_password(
        user, body.current_password.get_secret_value(), body.new_password.get_secret_value()
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=_responses(401, 403, 409, weak_password=True),
)
async def create_user(
    body: UserCreate, actor: Creator, service: UserServiceDep, storage: FileStorageDep
) -> UserResponse:
    new_user = NewUser(
        password=body.password.get_secret_value(),
        phone=body.phone,
        email=body.email,
        role=body.role,
        first_name=body.first_name,
        last_name=body.last_name,
        middle_name=body.middle_name,
    )
    return await user_response(await service.create(actor, new_user), storage)


@router.get("", responses=_responses(401, 403))
async def list_users(
    params: Annotated[PageParams, Query()],
    _: Viewer,
    service: UserServiceDep,
    storage: FileStorageDep,
) -> Page[UserResponse]:
    users, total = await service.list(params.limit, params.offset)
    return Page(
        items=[await user_response(user, storage) for user in users],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.get("/{user_id}", responses=_responses(401, 403, 404))
async def read_user(
    user_id: uuid.UUID, _: Viewer, service: UserServiceDep, storage: FileStorageDep
) -> UserResponse:
    return await user_response(await service.get(user_id), storage)


@router.patch("/{user_id}", responses={**_responses(401, 403, 404, 409), 422: _LOGIN_REQUIRED_422})
async def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    actor: Editor,
    service: UserServiceDep,
    storage: FileStorageDep,
) -> UserResponse:
    changes = cast(UserChanges, body.model_dump(exclude_unset=True))
    return await user_response(await service.update(actor, user_id, changes), storage)


@router.patch("/{user_id}/status", responses=_responses(401, 403, 404))
async def set_user_status(
    user_id: uuid.UUID,
    body: StatusUpdate,
    actor: Editor,
    service: UserServiceDep,
    storage: FileStorageDep,
) -> UserResponse:
    return await user_response(await service.set_status(actor, user_id, body.is_active), storage)


@router.patch("/{user_id}/role", responses=_responses(401, 403, 404))
async def set_user_role(
    user_id: uuid.UUID,
    body: RoleUpdate,
    actor: RoleManager,
    service: UserServiceDep,
    storage: FileStorageDep,
) -> UserResponse:
    return await user_response(await service.set_role(actor, user_id, body.role), storage)


@router.post(
    "/{user_id}/password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_responses(401, 403, 404, weak_password=True),
)
async def set_user_password(
    user_id: uuid.UUID, body: PasswordSet, actor: Editor, service: UserServiceDep
) -> None:
    await service.set_password(actor, user_id, body.password.get_secret_value())
