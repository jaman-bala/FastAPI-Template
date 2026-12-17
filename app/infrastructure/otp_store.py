from redis.asyncio import Redis

from app.services.ports import OtpPurpose

# otp:{purpose}:{phone} — hash {token провайдера, attempts}, TTL как у кода у провайдера.
# Все записи — Lua-скрипты: Redis выполняет их атомарно.

_SAVE = """
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'token', ARGV[1], 'attempts', 0)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
"""

# Попытка считается до проверки у провайдера: параллельные запросы не обойдут лимит
_TAKE_ATTEMPT = """
local token = redis.call('HGET', KEYS[1], 'token')
if not token then
  return false
end
if redis.call('HINCRBY', KEYS[1], 'attempts', 1) > tonumber(ARGV[1]) then
  redis.call('DEL', KEYS[1])
  return false
end
return token
"""

_CONSUME = """
if redis.call('HGET', KEYS[1], 'token') == ARGV[1] then
  redis.call('DEL', KEYS[1])
  return 1
end
return 0
"""


def _key(purpose: OtpPurpose, phone: str) -> str:
    return f"otp:{purpose}:{phone}"


class RedisOtpStore:
    def __init__(self, redis: Redis, ttl_seconds: int) -> None:
        self._ttl = ttl_seconds
        self._save = redis.register_script(_SAVE)
        self._take_attempt = redis.register_script(_TAKE_ATTEMPT)
        self._consume = redis.register_script(_CONSUME)

    async def save(self, purpose: OtpPurpose, phone: str, token: str) -> None:
        await self._save(keys=[_key(purpose, phone)], args=[token, self._ttl])

    async def take_attempt(self, purpose: OtpPurpose, phone: str, max_attempts: int) -> str | None:
        token: str | None = await self._take_attempt(
            keys=[_key(purpose, phone)], args=[max_attempts]
        )
        return token

    async def consume(self, purpose: OtpPurpose, phone: str, token: str) -> bool:
        return bool(await self._consume(keys=[_key(purpose, phone)], args=[token]))
