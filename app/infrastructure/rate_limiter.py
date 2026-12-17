from redis.asyncio import Redis

from app.domain.exceptions import RateLimitedError

_HIT = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
  ttl = tonumber(ARGV[1])
  redis.call('EXPIRE', KEYS[1], ttl)
end
return {count, ttl}
"""

_PREFIX = "ratelimit:"


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._hit = redis.register_script(_HIT)

    async def hit(self, key: str, limit: int, window_seconds: int) -> None:
        count, ttl = await self._hit(keys=[_PREFIX + key], args=[window_seconds])
        if int(count) > limit:
            raise RateLimitedError("Too many attempts, try again later", max(int(ttl), 1))

    async def reset(self, key: str) -> None:
        await self._redis.delete(_PREFIX + key)
