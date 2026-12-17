import uuid

import structlog

from app.domain.exceptions import AuthenticationError, StorageUnavailableError
from app.domain.users import User
from app.services.ports import (
    INVALID_TOKEN_MESSAGE,
    FileStorage,
    ImageProcessor,
    RateLimiter,
    UserRepository,
)

logger = structlog.get_logger(__name__)

UPLOADS_PER_HOUR = 20
AVATAR_CONTENT_TYPE = "image/webp"


class AvatarService:
    def __init__(
        self,
        users: UserRepository,
        storage: FileStorage,
        images: ImageProcessor,
        limiter: RateLimiter,
    ) -> None:
        self._users = users
        self._storage = storage
        self._images = images
        self._limiter = limiter

    async def check_limit(self, user_id: uuid.UUID) -> None:
        await self._limiter.hit(f"avatar:user:{user_id}", UPLOADS_PER_HOUR, 3600)

    async def set(self, user_id: uuid.UUID, data: bytes) -> tuple[User, str | None]:
        avatar = await self._images.to_avatar(data)
        key = f"{uuid.uuid4().hex}.webp"
        await self._storage.put(key, avatar, AVATAR_CONTENT_TYPE)
        try:
            user = await self._active_user_for_update(user_id)
            old_key = user.photo
            user.photo = key
            await self._users.save(user)
        except Exception:
            await self._delete_orphan(key)
            raise
        logger.info("user_avatar_set", user_id=str(user_id))
        return user, old_key

    async def remove(self, user_id: uuid.UUID) -> tuple[User, str | None]:
        user = await self._active_user_for_update(user_id)
        old_key = user.photo
        if old_key is None:
            return user, None
        user.photo = None
        await self._users.save(user)
        logger.info("user_avatar_removed", user_id=str(user_id))
        return user, old_key

    async def delete_file(self, key: str) -> None:
        await self._storage.delete(key)

    async def _active_user_for_update(self, user_id: uuid.UUID) -> User:
        user = await self._users.get_for_update(user_id)
        if user is None or not user.is_active:
            raise AuthenticationError(INVALID_TOKEN_MESSAGE)
        return user

    async def _delete_orphan(self, key: str) -> None:
        try:
            await self._storage.delete(key)
        except StorageUnavailableError:
            logger.error("avatar_orphaned", key=key)
