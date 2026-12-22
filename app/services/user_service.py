import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypedDict

import structlog

from app.domain.enums import Permission, UserRole
from app.domain.exceptions import (
    LoginRequiredError,
    PermissionDeniedError,
    UserNotFoundError,
    WrongPasswordError,
)
from app.domain.login import is_email_login
from app.domain.password_policy import ensure_password_allowed
from app.domain.permissions import get_permissions_by_role
from app.domain.users import User
from app.services.auth_service import LoginLimits
from app.services.ports import PasswordHasher, RateLimiter, SessionStore, UserRepository

logger = structlog.get_logger(__name__)

USER_NOT_FOUND_MESSAGE = "User not found"
NOT_ENOUGH_PERMISSIONS_MESSAGE = "Not enough permissions"
LOGIN_REQUIRED_MESSAGE = "User must have a phone or an email"


@dataclass(frozen=True, slots=True)
class NewUser:
    password: str = field(repr=False)
    phone: str | None = None
    email: str | None = None
    role: UserRole = UserRole.USER
    first_name: str | None = None
    last_name: str | None = None
    middle_name: str | None = None


class ProfileChanges(TypedDict, total=False):
    """Только присланные поля; None очищает поле."""

    first_name: str | None
    last_name: str | None
    middle_name: str | None


class UserChanges(ProfileChanges, total=False):
    phone: str | None
    email: str | None


class UserService:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionStore,
        passwords: PasswordHasher,
        limiter: RateLimiter,
        limits: LoginLimits,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._passwords = passwords
        self._limiter = limiter
        self._limits = limits

    async def update_profile(self, user: User, changes: ProfileChanges) -> User:
        _apply(user, changes)
        await self._users.save(user)
        logger.info(
            "user_updated", actor_id=str(user.id), user_id=str(user.id), fields=sorted(changes)
        )
        return user

    async def change_password(self, user: User, current: str, new: str) -> None:
        key = f"password:user:{user.id}"
        await self._limiter.hit(key, self._limits.per_account, self._limits.window_seconds)
        if not await self._passwords.verify(current, user.hashed_password):
            raise WrongPasswordError("Current password is incorrect")
        await self._limiter.reset(key)
        ensure_password_allowed(new, user.phone, user.email)
        user.hashed_password = await self._passwords.hash(new)
        await self._users.save(user)
        await self._sessions.revoke_all(user.id)
        logger.info("user_password_changed", actor_id=str(user.id), user_id=str(user.id))

    async def create(self, actor: User, new_user: NewUser) -> User:
        if new_user.role is not UserRole.USER:
            _ensure_can_manage_roles(actor)
        user = await self._create(new_user)
        logger.info(
            "user_created", actor_id=str(actor.id), user_id=str(user.id), role=user.role.value
        )
        return user

    async def create_superuser(self, login: str, password: str) -> User:
        """Для CLI: первый суперюзер создаётся без actor."""
        is_email = is_email_login(login)
        new_user = NewUser(
            password=password,
            phone=None if is_email else login,
            email=login if is_email else None,
            role=UserRole.SUPERUSER,
        )
        user = await self._create(new_user)
        logger.info("user_created", actor_id=None, user_id=str(user.id), role=user.role.value)
        return user

    async def list(self, limit: int, offset: int) -> tuple[Sequence[User], int]:
        return await self._users.list(limit, offset), await self._users.count()

    async def get(self, id: uuid.UUID) -> User:
        user = await self._users.get(id)
        if user is None:
            raise UserNotFoundError(USER_NOT_FOUND_MESSAGE)
        return user

    async def update(self, actor: User, id: uuid.UUID, changes: UserChanges) -> User:
        target = await self._lock_target(actor, id)
        phone = changes.get("phone", target.phone)
        email = changes.get("email", target.email)
        if phone is None and email is None:
            raise LoginRequiredError(LOGIN_REQUIRED_MESSAGE)
        login_changed = (phone, email) != (target.phone, target.email)
        _apply(target, changes)
        await self._users.save(target)
        if login_changed:
            await self._sessions.revoke_all(target.id)
        logger.info(
            "user_updated", actor_id=str(actor.id), user_id=str(target.id), fields=sorted(changes)
        )
        return target

    async def set_status(self, actor: User, id: uuid.UUID, is_active: bool) -> User:
        _deny_self(actor, id, "You cannot change your own status")
        target = await self._lock_target(actor, id)
        target.is_active = is_active
        await self._users.save(target)
        if not is_active:
            await self._sessions.revoke_all(target.id)
        logger.info(
            "user_status_changed",
            actor_id=str(actor.id),
            user_id=str(target.id),
            is_active=is_active,
        )
        return target

    async def set_role(self, actor: User, id: uuid.UUID, role: UserRole) -> User:
        _ensure_can_manage_roles(actor)
        _deny_self(actor, id, "You cannot change your own role")
        target = await self._lock_target(actor, id)
        target.role = role
        await self._users.save(target)
        logger.info(
            "user_role_changed", actor_id=str(actor.id), user_id=str(target.id), role=role.value
        )
        return target

    async def set_password(self, actor: User, id: uuid.UUID, new: str) -> None:
        _deny_self(actor, id, "Use the change password endpoint for your own password")
        target = await self._lock_target(actor, id)
        ensure_password_allowed(new, target.phone, target.email)
        target.hashed_password = await self._passwords.hash(new)
        await self._users.save(target)
        await self._sessions.revoke_all(target.id)
        logger.info("user_password_set", actor_id=str(actor.id), user_id=str(target.id))

    async def _create(self, new_user: NewUser) -> User:
        if new_user.phone is None and new_user.email is None:
            raise LoginRequiredError(LOGIN_REQUIRED_MESSAGE)
        ensure_password_allowed(new_user.password, new_user.phone, new_user.email)
        user = User(
            phone=new_user.phone,
            hashed_password=await self._passwords.hash(new_user.password),
            role=new_user.role,
            email=new_user.email,
            first_name=new_user.first_name,
            last_name=new_user.last_name,
            middle_name=new_user.middle_name,
        )
        return await self._users.save(user)

    async def _lock_target(self, actor: User, id: uuid.UUID) -> User:
        """Права проверяются по заблокированной строке: параллельная смена роли цели не даст
        админу изменить уже повышенного пользователя."""
        target = await self._users.get_for_update(id)
        if target is None:
            raise UserNotFoundError(USER_NOT_FOUND_MESSAGE)
        # Иначе админ задал бы пароль или телефон другому админу или суперюзеру и вошёл под ним
        if target.role is not UserRole.USER:
            _ensure_can_manage_roles(actor)
        return target


def _apply(user: User, changes: Mapping[str, object]) -> None:
    for name, value in changes.items():
        setattr(user, name, value)


def _ensure_can_manage_roles(actor: User) -> None:
    if Permission.USERS_MANAGE_ROLES not in get_permissions_by_role(actor.role):
        raise PermissionDeniedError(NOT_ENOUGH_PERMISSIONS_MESSAGE)


def _deny_self(actor: User, id: uuid.UUID, message: str) -> None:
    if actor.id == id:
        raise PermissionDeniedError(message)
