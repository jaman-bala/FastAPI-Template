import secrets

import structlog
from redis.asyncio import Redis

from app.domain.phone import mask_phone

logger = structlog.get_logger(__name__)

_PREFIX = "otp_console:"


class ConsoleOtpProvider:
    """Для разработки: код пишется в лог вместо SMS. Код лежит в Redis, а не в памяти
    процесса, поэтому работает и с несколькими воркерами."""

    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    async def send(self, phone: str) -> str:
        code = f"{secrets.randbelow(1_000_000):06d}"
        token = secrets.token_hex(16)
        await self._redis.set(_PREFIX + token, code, ex=self._ttl)
        logger.warning("otp_console_code", phone=mask_phone(phone), code=code)
        return token

    async def verify(self, token: str, code: str) -> bool:
        stored = await self._redis.get(_PREFIX + token)
        return isinstance(stored, str) and secrets.compare_digest(stored.encode(), code.encode())
