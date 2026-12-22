import ipaddress
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.domain.enums import Permission
from app.domain.exceptions import AuthenticationError, PermissionDeniedError
from app.domain.permissions import get_permissions_by_role
from app.domain.users import User
from app.infrastructure.task_runner import TaskRunner
from app.repositories.note_repo import SqlNoteRepository
from app.repositories.user_repo import SqlUserRepository
from app.services.auth_service import AuthService, LoginLimits, Principal
from app.services.avatar_service import AvatarService
from app.services.note_service import NoteService
from app.services.password_reset_service import PasswordResetService
from app.services.ports import FileStorage
from app.services.user_service import UserService


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()


SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]


def get_settings_from_app(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(get_settings_from_app)]


def _login_limits(settings: Settings) -> LoginLimits:
    return LoginLimits(
        per_account=settings.LOGIN_MAX_ATTEMPTS_PER_ACCOUNT,
        per_ip=settings.LOGIN_MAX_ATTEMPTS_PER_IP,
        window_seconds=settings.LOGIN_WINDOW_SECONDS,
    )


def get_auth_service(request: Request, session: SessionDep, settings: SettingsDep) -> AuthService:
    state = request.app.state
    return AuthService(
        users=SqlUserRepository(session),
        sessions=state.session_store,
        tokens=state.token_codec,
        passwords=state.password_hasher,
        limiter=state.rate_limiter,
        limits=_login_limits(settings),
    )


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_user_service(request: Request, session: SessionDep, settings: SettingsDep) -> UserService:
    state = request.app.state
    return UserService(
        users=SqlUserRepository(session),
        sessions=state.session_store,
        passwords=state.password_hasher,
        limiter=state.rate_limiter,
        limits=_login_limits(settings),
    )


UserServiceDep = Annotated[UserService, Depends(get_user_service)]


def get_password_reset_service(
    request: Request, session: SessionDep, settings: SettingsDep
) -> PasswordResetService:
    state = request.app.state
    return PasswordResetService(
        users=SqlUserRepository(session),
        otp=state.otp_service,
        sessions=state.session_store,
        passwords=state.password_hasher,
        limiter=state.rate_limiter,
        limits=_login_limits(settings),
    )


PasswordResetServiceDep = Annotated[PasswordResetService, Depends(get_password_reset_service)]


def get_avatar_service(request: Request, session: SessionDep) -> AvatarService:
    state = request.app.state
    return AvatarService(
        users=SqlUserRepository(session),
        storage=state.file_storage,
        images=state.image_processor,
        limiter=state.rate_limiter,
    )


AvatarServiceDep = Annotated[AvatarService, Depends(get_avatar_service)]


def get_note_service(session: SessionDep) -> NoteService:
    return NoteService(notes=SqlNoteRepository(session))


NoteServiceDep = Annotated[NoteService, Depends(get_note_service)]


def get_file_storage(request: Request) -> FileStorage | None:
    storage: FileStorage | None = request.app.state.file_storage
    return storage


FileStorageDep = Annotated[FileStorage | None, Depends(get_file_storage)]


def get_task_runner(request: Request) -> TaskRunner:
    runner: TaskRunner = request.app.state.task_runner
    return runner


TaskRunnerDep = Annotated[TaskRunner, Depends(get_task_runner)]

bearer_scheme = HTTPBearer(auto_error=False)


async def get_principal(
    service: AuthServiceDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> Principal:
    if credentials is None:
        raise AuthenticationError("Not authenticated")
    return await service.authenticate(credentials.credentials)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


async def get_current_user(principal: PrincipalDep) -> User:
    return principal.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require(*permissions: Permission) -> Callable[[User], Awaitable[User]]:

    async def dependency(user: CurrentUser) -> User:
        granted = get_permissions_by_role(user.role)
        if not set(permissions) <= granted:
            raise PermissionDeniedError("Not enough permissions")
        return user

    return dependency


def get_client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    try:
        address = ipaddress.ip_address(request.client.host)
    except ValueError:
        return request.client.host
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


ClientIpDep = Annotated[str, Depends(get_client_ip)]
